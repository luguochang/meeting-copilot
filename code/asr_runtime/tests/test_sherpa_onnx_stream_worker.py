"""X-ASR JSONL protocol tests. The timing probe never substitutes for model QA."""
import base64
from pathlib import Path
import wave

import numpy as np
import pytest

from scripts import sherpa_onnx_stream_worker as worker


def encoded(samples, dtype="<f4"):
    return base64.b64encode(np.array(samples, dtype=dtype).tobytes()).decode("ascii")


class StreamProbe:
    """Record the decoding order and expose a snapshot after input_finished."""

    def __init__(self, terminal):
        self.fragments = []
        self.decoded = 0
        self.finished = False
        self.terminal = terminal

    def accept_waveform(self, rate, samples):
        assert rate == 16_000 and samples.dtype == np.float32
        assert not self.finished
        self.fragments.append(samples)

    def input_finished(self):
        assert not self.finished
        self.finished = True


class ModelProbe:
    def __init__(self, terminals):
        self.terminals = iter(terminals)
        self.streams = []

    def create_stream(self):
        stream = StreamProbe(next(self.terminals))
        self.streams.append(stream)
        return stream

    def is_ready(self, stream):
        return stream.decoded < len(stream.fragments)

    def decode_stream(self, stream):
        stream.decoded += 1

    def get_result(self, stream):
        assert not self.is_ready(stream)
        return stream.terminal if stream.finished else stream.terminal[:stream.decoded]


@pytest.fixture
def events(monkeypatch):
    results = []

    def capture(event_type, session_id, **payload):
        results.append(dict(event_type=event_type, session_id=session_id, **payload))

    monkeypatch.delenv("MEETING_COPILOT_SHERPA_TAIL_SECONDS", raising=False)
    monkeypatch.setattr(worker, "emit", capture)
    return results


def send(engine, command, **fields):
    engine.dispatch(dict(command=command, session_id="meeting", **fields))


def test_drafts_are_cumulative_and_boundary_retries_do_not_touch_new_audio(events):
    model = ModelProbe(["现在不行", "十五万"])
    engine = worker.Worker(model)
    send(engine, "start_session")
    send(engine, "audio", pcm_base64=encoded([0.25]))
    send(engine, "audio", pcm_base64=encoded([-0.5]))
    send(engine, "flush_utterance", boundary_id="first")
    send(engine, "audio", pcm_base64=encoded([0.375]))
    send(engine, "flush_utterance", boundary_id="first")
    send(engine, "end_session", boundary_id="last")

    snapshots = [e for e in events if "text" in e]
    assert [e["text"] for e in snapshots] == ["现", "现在", "现在不行", "十", "十五万"]
    assert [e["segment_seq"] for e in snapshots] == [1, 1, 1, 2, 2]
    assert len({e["segment_id"] for e in snapshots[:3]}) == 1
    assert snapshots[0]["partial_semantics"] == "cumulative_snapshot"
    assert snapshots[-1]["event_type"] == "final"
    acks = [e for e in events if e["event_type"] == "utterance_boundary_complete"]
    assert [(a["boundary_id"], a["segment_seq"], a["duplicate"]) for a in acks] == [
        ("first", 1, False), ("first", 1, True), ("last", 2, False),
    ]
    assert events.index(snapshots[2]) < events.index(acks[0])
    assert events.index(snapshots[4]) < events.index(acks[2])
    assert len(model.streams) == 2
    assert [len(s.fragments) for s in model.streams] == [3, 2]
    assert events[-2]["internal_padding_samples"] == 48_000
    assert events[-2]["input_samples"] == 3


@pytest.mark.parametrize("terminal", ["现在不行", "十五万", "先别发"])
def test_only_the_decoder_sees_silence_and_terminal_snapshot_precedes_ack(
    events, terminal, tmp_path, monkeypatch,
):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.syspath_prepend(str(root / "code/core"))
    monkeypatch.syspath_prepend(str(root / "code/web_mvp/backend"))
    from meeting_copilot_web_mvp.audio_assets import RealtimeWavAssetWriter

    model = ModelProbe([terminal])
    engine = worker.Worker(model)
    writer = RealtimeWavAssetWriter(data_dir=tmp_path, session_id="meeting", source_type="microphone")
    raw = np.array([-32768, 0, 1, 32767], dtype="<i2")
    writer.write_float32_pcm((raw.astype(np.float32) / 32768).tobytes())
    send(engine, "start_session", pcm_format="pcm16")
    send(engine, "audio", pcm_base64=base64.b64encode(raw.tobytes()).decode("ascii"))
    send(engine, "end_session")
    recording = writer.close()
    stream = model.streams[0]
    assert stream.finished
    assert list(stream.fragments[0]) == [-1, 0, 1 / 32768, 32767 / 32768]
    assert len(stream.fragments[1]) == 24_000 and not np.any(stream.fragments[1])
    with wave.open(str(tmp_path / recording["relative_path"]), "rb") as wav:
        assert wav.getnframes() == len(raw) and wav.getframerate() == 16_000
    assert events[-4]["text"] == terminal
    assert events[-3]["event_type"] == "utterance_boundary_complete"
    assert events[-2]["input_samples"] == len(raw)
    assert events[-2]["internal_padding_samples"] == 24_000


@pytest.mark.parametrize(("value", "expected"), [
    ("1.49", 1.5), ("1.75", 1.75), ("2.01", 2.0), ("nan", 1.5), ("bad", 1.5),
])
def test_tail_is_bounded(monkeypatch, value, expected):
    monkeypatch.setenv("MEETING_COPILOT_SHERPA_TAIL_SECONDS", value)
    assert worker.tail_seconds() == expected


@pytest.mark.parametrize("fields", [
    {"pcm_format": "pcm16be"}, {"sample_rate": 8000}, {"channels": 2}, {"channels": True},
    {"pcm_format": "pcm16", "audio_encoding": "pcm_f32le"},
    {"pcm_base64": "!"}, {"pcm_base64": ""}, {"pcm_base64": "AQI="},
    {"pcm_base64": encoded([np.nan])}, {"pcm_base64": encoded([np.inf])},
    {"pcm_base64": encoded([1.125])}, {"pcm_base64": encoded([-1.01])},
])
def test_reject_bad_audio_before_decode(events, fields):
    model = ModelProbe([])
    engine = worker.Worker(model)
    send(engine, "start_session")
    with pytest.raises(worker.ProtocolError):
        send(engine, "audio", **{"pcm_base64": encoded([0.5]), **fields})
    assert not model.streams


def test_no_format_switch_or_session_leak_after_abort(events):
    model = ModelProbe(["旧稿", "新稿"])
    engine = worker.Worker(model)
    send(engine, "start_session")
    send(engine, "audio", pcm_base64=encoded([-1, 0, 1]))
    with pytest.raises(worker.ProtocolError, match="pcm_format_changed"):
        send(engine, "audio", pcm_format="pcm16", pcm_base64=encoded([32], "<i2"))
    with pytest.raises(worker.ProtocolError, match="session_mismatch"):
        engine.dispatch(dict(command="end_session", session_id="other"))
    send(engine, "abort_session")
    assert not model.streams[0].finished
    assert events[-1]["event_type"] == "session_aborted"
    assert events[-2]["internal_padding_samples"] == 0
    send(engine, "start_session")
    send(engine, "audio", pcm_format="pcm16", pcm_base64=encoded([32], "<i2"))
    send(engine, "end_session")
    assert [e["text"] for e in events if e["event_type"] == "final"] == ["新稿"]


def test_empty_session_never_synthesizes_speech(events):
    model = ModelProbe([])
    engine = worker.Worker(model)
    send(engine, "start_session")
    send(engine, "end_session")
    assert not model.streams
    assert events[-1]["final_emitted"] is False
    assert events[-2]["input_samples"] == events[-2]["internal_padding_samples"] == 0

