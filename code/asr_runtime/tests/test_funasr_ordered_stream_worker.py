"""Transport regression for buffered live PCM. Real model quality is gated separately."""
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest


class ChunkRecorder:
    def __init__(self):
        self.consumed = []

    def generate(self, **options):
        self.consumed.append(len(options["input"]))
        return []


@pytest.fixture
def pipeline(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import funasr_ordered_stream_worker as worker

    protocol = worker.protocol
    model = ChunkRecorder()
    events = []
    monkeypatch.setattr(protocol, "_write_event", lambda data: events.append((data, sum(model.consumed))))
    return worker.OrderedRecognizer(protocol.parse_args(["--resident"]), model, np), protocol, events


def test_queued_audio_consumed_before_boundary_and_repeated_ack_preserves_next_tail(pipeline):
    worker, protocol, events = pipeline

    def command(verb, **fields):
        return protocol.encode_resident_command(verb, session_id="cold", **fields)

    audio = command("audio", pcm_bytes=np.full(1600, 0.2, dtype="<f4").tobytes())
    boundary = command("flush_utterance", boundary_id="turn-1")
    worker.serve(BytesIO(command("start_session") + audio * 79 + boundary +
                         audio + boundary + command("end_session")))
    acks = [(event["duplicate"], event["utterance_index"], count) for event, count in events
            if event["event_type"] == "utterance_boundary_complete"]
    assert acks == [(False, 1, 79 * 1600), (True, 1, 79 * 1600)]
    assert events[-1][0]["event_type"] == "session_ended"
    assert events[-1][1] == 80 * 1600
    assert worker.state is None


def test_abort_rejects_late_audio_without_reusing_session(pipeline):
    worker, protocol, events = pipeline
    data = b"".join(protocol.encode_resident_command(name, session_id="a")
                    for name in ("start_session", "abort_session", "end_session"))
    with pytest.raises(protocol.ResidentProtocolError, match="no_active_session"):
        worker.serve(BytesIO(data))
    assert events[-1][0]["event_type"] == "session_aborted"
    assert worker.state is None
