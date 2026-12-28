"""Receipt and durability fault injection. These doubles never supply recognized text."""
from __future__ import annotations

import asyncio
import json
import struct
import threading
import wave

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import app as application
from meeting_copilot_web_mvp import asr_stream
from meeting_copilot_web_mvp.asr_live_repository import InMemoryAsrLiveSessionRepository

VOICE = struct.pack("<f", .125) * 4800
QUIET = bytes(4800 * 4)


class FaultAdapter:
    provider = "funasr_realtime"
    provider_mode = "real"
    is_mock = False
    fallback_used = False
    record_on_load_failure = True
    _seq = 0

    def __init__(self, failure):
        self.failure = failure
        self.barrier = threading.Event()
        self.concurrent_commit = False

    def wait_ready(self, timeout):
        return True

    def recognize_chunk(self, pcm):
        self._seq += 1
        if self.failure == "decode":
            raise RuntimeError("deliberate recognizer fault")
        return []

    def flush_utterance(self, boundary_id, timeout):
        if self.failure == "timeout":
            self.concurrent_commit |= self.barrier.wait(.5)
            raise TimeoutError("deliberate boundary timeout")
        return []

    def finalize(self):
        if self.failure == "finalize":
            raise RuntimeError("deliberate terminal fault")
        return []

    def abort(self):
        pass


class Transport:
    def __init__(self, messages):
        self.messages = list(messages)
        self.events = []

    async def accept(self):
        pass

    async def send_text(self, value):
        self.events.append(json.loads(value))

    async def close(self):
        pass

    async def receive(self):
        if not self.messages:
            raise ConnectionError("socket dropped")
        await asyncio.sleep(0)
        return self.messages.pop(0)


def exercise(tmp_path, monkeypatch, frames, fault=None, ends=True, mode="llm_only", **kw):
    adapter = FaultAdapter(fault)
    monkeypatch.setattr(asr_stream, "get_recognizer", lambda sid: adapter)
    repo = InMemoryAsrLiveSessionRepository()
    messages = [{"bytes": p} for p in frames] + ([{"text": "END"}] if ends else [{"type": "websocket.disconnect"}])
    transport = Transport(messages)
    asyncio.run(asr_stream.handle_stream(
        transport, "integrity", asr_live_repo=repo, audio_source="browser_live_mic",
        audio_asset_data_dir=tmp_path, correction_mode=mode, emit_transport_ready=True,
        on_audio_chunk_committed=lambda chunk: adapter.barrier.set(), **kw,
    ))
    return adapter, transport.events, repo.get("integrity")


@pytest.mark.parametrize("fault", ["timeout", "decode", "finalize"])
def test_recognizer_failure_cannot_truncate_recording(tmp_path, monkeypatch, fault):
    frames = [VOICE, QUIET, QUIET, QUIET, *([VOICE] * 18)]
    adapter, events, record = exercise(tmp_path, monkeypatch, frames, fault)
    with wave.open(str(tmp_path / record["audio"]["relative_path"])) as wav:
        assert wav.getnframes() == 4800 * len(frames)
    if fault == "timeout":
        assert adapter.concurrent_commit, "the 5-second journal chunk must commit while the VAD boundary waits"
        assert "funasr_boundary_ack_timeout" in record["degradation_reasons"]
    assert events[-1]["event_type"] == "end_of_stream"
    assert events[-1]["recording_saved"] and events[-1]["audio_status"] == "saved"
    assert events[-1]["confirmed_duration_ms"] == 6600
    assert events[-1]["received_samples"] == events[-1]["persisted_samples"] == 105600
    assert events[-1]["gaps"] == []
    assert not any(e["event_type"] == "final" for e in events)


def test_disconnect_preserves_confirmed_duration_without_claiming_a_complete_tail(tmp_path, monkeypatch):
    _, _, record = exercise(tmp_path, monkeypatch, [VOICE, VOICE], ends=False)
    audio = record["audio"]
    assert audio["status"] == "partial" and audio["confirmed_duration_ms"] == 600
    assert audio["gaps"] == [{"start_ms": 600, "end_ms": None, "reason": "transport_interrupted"}]


def test_cold_refiner_does_not_gate_realtime_admission(tmp_path, monkeypatch):
    from meeting_copilot_web_mvp.asr import ws_session
    calls = []
    monkeypatch.setattr(ws_session, "retain_refiner_for_meeting", lambda sid: True)
    monkeypatch.setattr(ws_session, "release_refiner_for_meeting", lambda sid: None)
    monkeypatch.setattr(ws_session, "get_refiner_readiness_waiter", lambda sid: lambda *a: calls.append(a) or False)
    adapter, events, record = exercise(tmp_path, monkeypatch, [QUIET], mode="local_and_llm")
    assert not calls
    assert adapter._seq == 1
    assert "asr_ready" in [e["event_type"] for e in events]
    assert "asr_ready_buffer_overflow" not in record["degradation_reasons"]


def test_claimed_end_later_than_persisted_reaches_snapshot_and_audio_api(tmp_path, monkeypatch):
    monkeypatch.setattr(asr_stream, "get_recognizer", lambda sid: FaultAdapter(None))
    app = application.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        mid = "fault-injection"
        url = f"/v2/meetings/{mid}"
        assert client.post("/v2/meetings", json={"meeting_id": mid}).is_success
        assert client.put(url + "/preparation", json={"notice_acknowledged": True}).is_success
        with client.websocket_connect(f"/live/asr/stream/ws/{mid}?audio_source=browser_live_mic") as ws:
            hello = ws.receive_json()
            assert hello.get("supports_end_samples") is True
            ws.send_bytes(QUIET)
            ws.send_json({"command": "END", "sent_samples": 8000})
            while (last := ws.receive_json())["event_type"] != "end_of_stream":
                pass
            assert last["audio_status"] == "partial"
            assert not last["recording_saved"]
            assert last["gaps"] == [{"start_ms": 300, "end_ms": 500, "reason": "missing_tail"}]
            assert ws.receive()["type"] == "websocket.close"
        for audio in (client.get(url + "/snapshot").json()["audio"], client.get(url + "/audio").json()):
            assert audio["status"] == "partial_failure"
            assert audio["gaps"] == last["gaps"]
            assert audio["confirmed_duration_ms"] == 300
        app.state.v2_persistence.end_meeting(meeting_id=mid, now_ms=2000000000000)
        failed = client.get("/v2/meetings?status=failed").json()["meetings"]
        assert [(row["id"], row["audio_status"]) for row in failed] == [(mid, "partial_failure")]
        assert not client.get("/v2/meetings?status=ready").json()["meetings"]


def test_failed_journal_seal_has_no_success_receipt(tmp_path, monkeypatch):
    def fail_seal(asset):
        raise OSError("seal callback rejected")

    _, events, record = exercise(tmp_path, monkeypatch, [VOICE, VOICE], on_audio_recording_sealed=fail_seal)
    last = events[-1]
    assert last["event_type"] == "provider_error" and last["error_code"] == "recording_seal_failed"
    assert not last["recording_saved"]
    assert last["gaps"][-1]["reason"] == "recording_seal_failed"
    assert record["audio"]["status"] == "partial"
    assert not any(e["event_type"] == "end_of_stream" for e in events)


def test_recording_only_lost_reply_does_not_reseal_as_interrupted(tmp_path):
    from meeting_copilot_web_mvp.asr.recording_only import handle_recording_only_stream

    class LostReply(Transport):
        async def send_text(self, value):
            if json.loads(value)["event_type"] == "end_of_stream":
                raise ConnectionError("lost receipt")
            await super().send_text(value)

    repo = InMemoryAsrLiveSessionRepository()
    seals = []
    socket = LostReply([{"bytes": VOICE}, {"text": '{"command":"END","sent_samples":4800}'}])
    asyncio.run(handle_recording_only_stream(
        socket, "lost-reply", asr_live_repo=repo, audio_source="browser_live_mic",
        audio_asset_data_dir=tmp_path, degradation_reason="offline", on_audio_recording_sealed=seals.append,
    ))
    assert len(seals) == 1 and seals[0]["gaps"] == []
    assert repo.get("lost-reply")["audio"]["recording_saved"] is True


@pytest.mark.parametrize("gap", [
    {"start_ms": 130, "end_ms": 150, "reason": "browser_queue_overflow"},
    {"start_ms": 300, "end_ms": None, "reason": "browser_queue_overflow"},
])
def test_browser_unsent_pcm_keeps_a_durable_gap_even_if_sent_samples_match(tmp_path, monkeypatch, gap):
    monkeypatch.setattr(asr_stream, "get_recognizer", lambda sid: FaultAdapter(None))
    app = application.create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        mid = "browser-side-overflow"
        url = f"/v2/meetings/{mid}"
        assert client.post("/v2/meetings", json={"meeting_id": mid}).is_success
        assert client.put(url + "/preparation", json={"notice_acknowledged": True}).is_success
        with client.websocket_connect(f"/live/asr/stream/ws/{mid}?audio_source=browser_live_mic") as ws:
            ws.send_bytes(QUIET)
            ws.send_json({"command": "END", "sent_samples": 4800, "client_gaps": [{**gap, "reason": "untrusted"}]})
            while (last := ws.receive_json())["event_type"] != "end_of_stream":
                pass
            assert not last["recording_saved"]
            assert last["gaps"] == [gap]
            assert ws.receive()["type"] == "websocket.close"
        for audio in (client.get(url + "/snapshot").json()["audio"], client.get(url + "/audio").json()):
            assert audio["status"] == "partial_failure"
            assert audio["gaps"] == [gap]
            assert audio["confirmed_duration_ms"] == 300
