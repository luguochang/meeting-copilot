"""A shared intelligence job must not couple the two capture streams."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import asr_stream
from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.asr.ws_session import WsSession
from meeting_copilot_web_mvp.services.capture_journal import CaptureJournalMixin
from meeting_copilot_web_mvp.services.capture_policy import CapturePolicyMixin


def _final(track, epoch, text, offset=0):
    return {
        "source_track": track, "capture_epoch": epoch, "segment_id": "vad_endpoint_001",
        "text": text, "start_ms": 100, "end_ms": 1800, "timeline_offset_ms": offset,
    }


@pytest.mark.parametrize("first, second", [
    ("microphone", "system_audio"),
    ("system_audio", "microphone"),
])
def test_parallel_finals_keep_first_job_anchor_and_independent_track_history(tmp_path, first, second):
    state = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first").state
    store = state.v2_persistence
    try:
        store.create_meeting(meeting_id="dual", title=None, now_ms=1)
        initial = _final(first, 1, "周三启动小范围发布并收集用户反馈。")
        other = _final(second, 1, "张明负责在周二下午三点前检查备份。")
        resumed = _final(second, 2, "财务确认下个季度的专项预算。", offset=2200)
        commit = state.commit_v2_final
        origin = commit("dual", initial)
        job = origin["job_ids"]["intelligence"]
        trace = state.pipeline_traces.get(job)
        endpoint = trace.execution_snapshot()["provenance"]["speech_endpoint"]
        assert endpoint["attributes"]["source_track"] == first

        parallel = commit("dual", other)
        assert parallel["job_ids"]["intelligence"] == job
        assert not commit("dual", other)["created"]
        reconnect = commit("dual", resumed)
        assert reconnect["job_ids"]["intelligence"] == job
        assert trace.execution_snapshot()["provenance"]["speech_endpoint"] == endpoint
        assert trace.stage_marks["final_committed"].attributes["segment_id"] == origin["segment_id"]

        for result in (origin, parallel, reconnect):
            correction = state.pipeline_traces.get(result["job_ids"]["correction"])
            anchor = correction.execution_snapshot()["provenance"]["speech_endpoint"]
            assert anchor["attributes"]["source_track"] == result["source_track"]
        rows = store.list_transcript_segments("dual")["segments"]
        assert [(row["segment_id"], row["started_at_ms"]) for row in rows] == [
            (f"{first}:e1:vad_endpoint_001", 100),
            (f"{second}:e1:vad_endpoint_001", 100),
            (f"{second}:e2:vad_endpoint_001", 2300),
        ]
    finally:
        store.close()


@pytest.mark.parametrize("mode, source, clock, expected", [
    ("dual_track", "system_audio", 7000, 12100),
    ("dual_track", "browser_live_mic", 7000, 12100),
    ("microphone", "browser_live_mic", 3800, 12100),
])
def test_reconnected_browser_tracks_dont_inherit_another_tracks_clock(
    tmp_path, monkeypatch, mode, source, clock, expected,
):
    app = create_app(data_dir=tmp_path)
    store = app.state.v2_persistence
    store.create_meeting(meeting_id="dual", title=None, now_ms=1)

    async def stream(websocket, session_id, **options):
        # Replay a previous 8 s recording. This track stopped talking at 3.8 s,
        # while the shared meeting projection can contain another track's 7 s final.
        session = SimpleNamespace(websocket=websocket, existing_record={}, accumulated_finals=[{"end_ms": clock}])
        WsSession._init_endpoint(session)
        options["on_audio_recording_started"]({"track_id": options["native_track_id"]})
        start = int(session.stream_elapsed_ms) + 4100
        options["on_final_committed"]({
            "segment_id": "vad_endpoint_002", "text": "本轮会议确认预算。", "start_ms": start, "end_ms": start + 500,
        })
        await websocket.accept()
        await websocket.send_json({"event_type": "done"})

    def recording(self, session_id, metadata, **kwargs):
        return {"track": metadata["track_id"], "epoch": 2}

    monkeypatch.setattr(asr_stream, "handle_stream", stream)
    monkeypatch.setattr(CaptureJournalMixin, "_begin_v2_recording", recording)
    monkeypatch.setattr(CapturePolicyMixin, "_recording_timeline_offset_ms", lambda *_a, **_kw: 8000)
    monkeypatch.setattr(CapturePolicyMixin, "_latest_track_transcript_end_ms", lambda *_a: 3800)
    try:
        client = TestClient(app)
        client.put("/v2/meetings/dual/preparation", json={"input_source": mode, "notice_acknowledged": True}).raise_for_status()
        with client.websocket_connect(f"/live/asr/stream/ws/dual?audio_source={source}&capture_epoch=2") as socket:
            assert socket.receive_json() == {"event_type": "done"}
        row, = store.list_transcript_segments("dual")["segments"]
        assert (row["started_at_ms"], row["ended_at_ms"]) == (expected, expected + 500)
    finally:
        client.close()
        store.close()
