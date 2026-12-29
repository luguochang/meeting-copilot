"""Local engine admission, ordering and recording durability without physical devices."""
from __future__ import annotations

import io
import json
import struct
import threading
import time
import wave
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import app as application
from meeting_copilot_web_mvp.asr import loading_capture
from meeting_copilot_web_mvp.asr.engine_lifecycle import EngineBusy, EngineController
from meeting_copilot_web_mvp.asr.engine_registry import FUNASR, SHERPA, EngineError, engine_spec
from meeting_copilot_web_mvp.asr.engine_workers import LazySession
from meeting_copilot_web_mvp.asr.sidecar_manager import get_recognizer
from meeting_copilot_web_mvp.asr.vad_segmenter import VadSegmenterMixin


def eventually(check, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(.01)
    assert check()


class ControlledWorker:
    def __init__(self, spec):
        self.spec = spec
        self.started = self.ready = False

    def start(self):
        self.spec.events.append(("start", self.spec.name))
        self.started = True

    def wait_process_ready(self, timeout):
        self.ready = self.spec.barrier.wait(min(timeout, 4)) and not self.spec.crash
        return self.ready

    def status(self):
        return {"process_running": self.started, "process_ready": self.ready, "pid": 123 if self.started else None}

    def shutdown(self):
        self.spec.events.append(("stop", self.spec.name))
        self.ready = self.started = False

    def create_session(self, session_id, hotwords):
        self.spec.events.append(("session", session_id))
        return self

    def wait_ready(self, timeout):
        return self.ready

    def recognize_chunk(self, pcm):
        self.spec.chunks.append(pcm)
        return []

    def abort(self):
        self.spec.events.append(("abort", self.spec.name))


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.delenv("MEETING_COPILOT_ASR_ENGINE", raising=False)
    monkeypatch.setenv("MEETING_COPILOT_ASR_IDLE_SECONDS", "1")
    state = SimpleNamespace(events=[], barrier=threading.Event(), missing=None, crash=False, chunks=[])

    def spec(name):
        def verify(_dir):
            state.events.append(("verify", name))
            if name == state.missing:
                raise EngineError("模型缺失")
        return SimpleNamespace(name=name, events=state.events, barrier=state.barrier, chunks=state.chunks,
                               verify=verify, model_version="test", crash=state.crash,
                               missing=lambda: "模型缺失" if name == state.missing else "")

    controller = EngineController(tmp_path, factory=ControlledWorker, registry=spec)
    state.controller = controller
    yield state
    state.barrier.set()
    controller.close()


def test_web_runtime_lazy_even_with_pi_prewarm_flag(tmp_path, monkeypatch):
    monkeypatch.setenv("MEETING_COPILOT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MEETING_COPILOT_PREWARM_FUNASR", raising=False)
    monkeypatch.setenv("MEETING_COPILOT_PI_BRIDGE_PREWARM", "1")
    monkeypatch.setattr(application.asr_stream, "prewarm_funasr_resident_manager", lambda: pytest.fail("cold"))
    with TestClient(application.create_runtime_app()) as client:
        state = client.get("/providers/asr/engine").json()
        assert state["requested_engine"] == SHERPA
        assert state["browser_dual_track"] is True
        assert not state["process_running"] and state["pid"] is None
        assert not client.app.state.pi_coach_prewarm["attempted"]
        assert client.get("/providers/asr/runtime").json()["lazy_loading"]
        assert client.get("/v2/meetings/a/preparation").json()["correction_mode"] == "llm_only"
        url = "/v2/meetings/cold/preparation"
        assert client.put(url, json={}).json()["correction_mode"] == "llm_only"
        assert client.put(url, json={"correction_mode": "local_and_llm"}).is_success
        assert client.put(url, json={}).json()["correction_mode"] == "local_and_llm"


def test_preparation_is_single_flight_and_idle_respects_active_lease(model):
    c = model.controller
    assert c.status()["status"] == "idle_unloaded" and not model.events
    assert c.prepare()["status"] == "preparing"
    assert c.prepare()["status"] == "preparing"
    with pytest.raises(EngineBusy):
        c.release()
    model.barrier.set()
    eventually(lambda: c.status()["status"] == "ready")
    with c.capture():
        with pytest.raises(EngineBusy):
            c.release()
        time.sleep(1.1)
        assert c.status()["process_running"]
    eventually(lambda: c.status()["released"])
    assert not c.status()["process_running"]
    assert model.events.count(("start", SHERPA)) == 1
    c.prepare()
    eventually(lambda: c.status()["status"] == "ready")
    assert model.events.count(("start", SHERPA)) == 2
    assert c.release()["pid"] is None


def test_switch_waits_for_last_capture_and_commits_after_success(model, tmp_path):
    c = model.controller
    model.barrier.set()
    c.select(SHERPA)
    with c.capture():
        with c.capture():
            assert c.select(FUNASR)["pending_engine"] == FUNASR
            assert c.status()["active_sessions"] == 2
        assert c.status()["actual_engine"] == SHERPA
        assert ("start", FUNASR) not in model.events
    eventually(lambda: c.status()["actual_engine"] == FUNASR)
    assert model.events == [("verify", SHERPA), ("start", SHERPA), ("stop", SHERPA),
                            ("verify", FUNASR), ("start", FUNASR)]
    assert EngineController(tmp_path).capture_engine == FUNASR


@pytest.mark.parametrize("case", ["missing", "crash"])
def test_failed_switch_does_not_silently_start_other_weights(model, tmp_path, case):
    c = model.controller
    model.barrier.set()
    c.select(SHERPA)
    model.missing = FUNASR if case == "missing" else None
    model.crash = case == "crash"
    with pytest.raises(EngineError):
        c.select(FUNASR)
    assert c.capture_engine == SHERPA
    assert not c.status()["process_running"] and c.status()["fallback_reason"]
    assert json.loads((tmp_path/"asr-engine.json").read_text())["engine"] == SHERPA
    assert model.events.count(("start", SHERPA)) == 1
    assert model.events.count(("start", FUNASR)) == int(case == "crash")


def test_missing_xasr_never_uses_funasr_or_fake(model):
    model.missing = SHERPA
    with model.controller.capture():
        rec = get_recognizer("unavailable")
        assert isinstance(rec, LazySession) and not rec.is_mock
        assert not rec.wait_ready(1)
        assert model.controller.status()["status"] == "failed"
        assert model.events == [("verify", SHERPA)]


def test_warmup_replay_uses_sample_positions_and_bounded_bytes(monkeypatch):
    from collections import deque
    session = loading_capture.LoadingCaptureMixin()
    session.pending_messages = deque()
    session.pending_message_limit = 3
    session.pending_asr_audio_dropped = False
    session.loading_samples = session.replayed_samples = 0
    session.provider_metadata = {"degradation_reasons": []}
    monkeypatch.setattr(loading_capture, "MAX_PENDING_SAMPLES", 10)
    for size in [4, 6, 1]:
        session._queue_loading_pcm({}, bytes(size * 4))
    assert session.pending_asr_audio_dropped
    assert [session._take_buffered_message()["_sample_start"] for _ in range(2)] == [0, 4]
    assert session.replayed_samples == 10 and not session.pending_messages


@pytest.mark.parametrize("case", ["overflow", "missing", "missing_before_pcm", "catch_up"])
def test_socket_records_every_input_sample_during_load(model, monkeypatch, tmp_path, case):
    if case == "overflow":
        monkeypatch.setattr(loading_capture, "MAX_PENDING_SAMPLES", 1600)
    if case.startswith("missing"):
        model.missing = SHERPA
    app = application.create_app(data_dir=tmp_path)
    app.state.asr_engines._factory = ControlledWorker
    app.state.asr_engines._registry = model.controller._registry
    mid = "cold-test"
    pcm = [struct.pack("<f", value) * 1600 for value in (.1, .2, .3)]
    with TestClient(app) as client:
        assert client.post("/v2/meetings", json={"meeting_id": mid}).is_success
        assert client.put(f"/v2/meetings/{mid}/preparation", json={"notice_acknowledged": True}).is_success
        with client.websocket_connect(f"/live/asr/stream/ws/{mid}?audio_source=browser_live_mic") as ws:
            assert ws.receive_json()["event_type"] == "asr_starting"
            early = ws.receive_json() if case == "missing_before_pcm" else None
            ws.send_bytes(pcm[0])
            ws.send_bytes(pcm[1])
            if case == "catch_up":
                model.barrier.set()
                assert ws.receive_json()["event_type"] == "asr_ready"
                eventually(lambda: len(model.chunks) == 2)
                assert model.chunks == pcm[:2]
                ws.close()
                return
            notice = early or ws.receive_json()
            assert notice["event_type"] == "asr_recording_only"
            assert "录音中，转写待补" in notice["message"]
            ws.send_bytes(pcm[2])
            model.barrier.set()
            ws.send_text("END")
            assert ws.receive_json()["event_type"] == "end_of_stream"
            assert ws.receive()["type"] == "websocket.close"
            eventually(lambda: app.state.asr_engines.status()["active_sessions"] == 0)
        result = client.get(f"/live/asr/sessions/{mid}/audio.wav")
        assert result.status_code == 200, result.content[:200]
        with wave.open(io.BytesIO(result.content)) as wav:
            assert wav.getnframes() == 4800
        assert not model.chunks
        assert not client.get(f"/v2/meetings/{mid}/snapshot").json()["segments"]


def test_xasr_registry_and_cumulative_drafts():
    spec = engine_spec(SHERPA)
    assert spec.supports_boundary_ack and spec.supports_punctuation and spec.supports_draft_replace
    assert not spec.supports_hotwords
    assert set(spec.files) == {"encoder.int8.onnx", "decoder.onnx", "joiner.int8.onnx", "tokens.txt"}
    vad = VadSegmenterMixin()
    vad.session_id = "short"
    vad.segment_snapshots = vad.is_funasr_realtime = True
    vad.endpoint_committed_source_text = "现在"
    vad.endpoint_final_count = vad.endpoint_committed_end_ms = 0
    vad._stream_normalized_text = lambda text: text
    vad.endpoint_candidate = {}
    for text in ("现在", "现在不行"):
        raw = dict(text=text, event_type="partial", partial_semantics="cumulative_snapshot", end_ms=550)
        event = vad._to_endpoint_partial(raw)
        vad._track_endpoint_candidate(raw, event)
        assert event["segment_id"] == "vad_endpoint_001"
        assert vad.endpoint_candidate["text"] == text


@pytest.mark.parametrize("condition", ["guard", "warming"])
def test_drained_xasr_end_keeps_tail_under_optional_refiner_pressure(monkeypatch, condition):
    from meeting_copilot_web_mvp import asr_refiner as refine
    from meeting_copilot_web_mvp.asr_stream import _WebSocketSession

    monkeypatch.setenv(refine.REALTIME_REFINER_POLICY_ENV, "on_demand")
    session = object.__new__(_WebSocketSession)
    session.llm_only_correction = False
    session.segment_snapshots = True
    text = "下一次确认会议在周三下午两点"
    final = {"event_type": "final", "text": text}
    if condition == "warming":
        result = refine.RefinementResult(text="", status="unavailable", reason=refine.WARMING_REFINEMENT_REASON)
        reason = refine.WARMING_ONLINE_FINAL_REASON
    else:
        result = refine.RefinementResult(text="", status="failed", reason="asr_capacity_unavailable")
        reason = refine.RESOURCE_GUARD_ONLINE_FINAL_REASON
    select = session._terminal_online_reason
    assert select(result, text, final, True, True) == reason
    assert select(result, text, final, False, True) is None
    assert select(result, text, final, True, False) is None
    assert select(result, text, None, True, True) is None
    assert select(result, text, {"event_type": "partial"}, True, True) is None
    session.segment_snapshots = False
    assert select(result, text, final, True, True) is None


def test_xasr_repetitions_keep_separate_spans_but_same_id_replaces():
    from meeting_copilot_web_mvp.asr.transcript_projection import TranscriptProjectionMixin

    projection = TranscriptProjectionMixin()
    projection.segment_snapshots = projection.is_funasr_realtime = True
    projection.l3_normalize_enabled = False
    projection.chunk_ms = 100
    projection.accumulated_finals = []
    projection.latest_partials = {}
    event = dict(segment_id="vad_endpoint_001", text="先别发", source_snapshot_text="先别发",
                 start_ms=0, end_ms=900, source_track="microphone", capture_epoch=1)
    assert projection._append_accumulated_final(event, 1)
    again = dict(event, segment_id="vad_endpoint_002", start_ms=1500, end_ms=2500)
    assert projection._append_accumulated_final(again, 2)
    assert not projection._append_accumulated_final(dict(again, text="先别发。"), 3)
    assert [(e["start_ms"], e["text"]) for e in projection.accumulated_finals] == [(0, "先别发"), (1500, "先别发。")]
    assert projection._append_accumulated_final(dict(event, capture_epoch=2), 4)


def test_timeout_reaps_python_child_before_ready(tmp_path):
    import os
    import sys
    from pathlib import Path

    from meeting_copilot_web_mvp.asr.worker_process import WorkerProcess

    # Report only the PID, never send the resident ready event.
    python = Path(sys.prefix) / "Scripts/python.exe" if os.name == "nt" else Path(sys.executable)
    pidfile = tmp_path / "child.pid"
    child = (
        "import os,pathlib,sys,time; "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(8)"
    )
    with WorkerProcess([str(python), "-I", "-B", "-c", child, str(pidfile)]) as process:
        try:
            eventually(lambda: pidfile.is_file() and pidfile.stat().st_size > 0)
            pid = int(pidfile.read_text())
        finally:
            process.kill()
        assert process.wait(3) is not None
        if os.name == "nt" and pid != process.pid:
            assert process._child_pid == pid
            assert process._child_handle is None
