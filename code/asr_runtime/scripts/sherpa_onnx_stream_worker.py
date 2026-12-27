"""Resident X-ASR worker. Input and output are UTF-8 JSON lines on private pipes.

The parent owns capture and segmentation. Each stream consumes only one
utterance. Synthetic tail samples never leave this process.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

import numpy as np

PROVIDER = "sherpa_xasr_960"
RATE = 16_000
MAX_PCM_BYTES = 4 * 1024 * 1024
MAX_LINE_BYTES = 6 * 1024 * 1024
FORMAT_KEYS = {"pcm_format", "audio_encoding", "sample_rate", "channels"}
FIELDS = {
    "start_session": FORMAT_KEYS | {"hotwords"},
    "audio": FORMAT_KEYS | {"pcm_base64"},
    "flush_utterance": {"boundary_id"},
    "end_session": {"boundary_id"},
    "abort_session": set(),
}
DTYPES = {
    "pcm_f32le": "<f4", "float32": "<f4", "f32le": "<f4", "float32le": "<f4",
    "pcm_s16le": "<i2", "pcm16": "<i2", "s16le": "<i2", "pcm16le": "<i2",
}


class ProtocolError(ValueError):
    """Only fixed reason codes are safe for the response pipe."""


def process_info() -> dict[str, Any]:
    return {
        "pid": os.getpid(),
        "torch_loaded": "torch" in sys.modules,
        "funasr_loaded": "funasr" in sys.modules,
        "provider": PROVIDER,
        "provider_mode": "real",
        "is_mock": False,
    }


def tail_seconds() -> float:
    try:
        value = float(os.environ.get("MEETING_COPILOT_SHERPA_TAIL_SECONDS", "1.5"))
    except ValueError:
        return 1.5
    return max(1.5, min(2.0, value)) if math.isfinite(value) else 1.5


def load_model(folder: Path):
    from sherpa_onnx import OnlineRecognizer

    return OnlineRecognizer.from_transducer(
        encoder=str(folder / "encoder.int8.onnx"),
        decoder=str(folder / "decoder.onnx"),
        joiner=str(folder / "joiner.int8.onnx"),
        tokens=str(folder / "tokens.txt"),
        model_type="zipformer2",
        decoding_method="greedy_search",
        enable_endpoint_detection=False,
        num_threads=2,
        sample_rate=RATE,
        provider="cpu",
    )


def audio_dtype(command: dict, previous: str | None) -> str | None:
    for field, expected in (("sample_rate", RATE), ("channels", 1)):
        value = command.get(field, expected)
        if type(value) is not int or value != expected:
            raise ProtocolError(f"invalid_{field}")
    for field in ("audio_encoding", "pcm_format"):
        if field not in command:
            continue
        value = command[field]
        if not isinstance(value, str) or value not in DTYPES:
            raise ProtocolError("invalid_pcm_format")
        if previous and previous != DTYPES[value]:
            raise ProtocolError("pcm_format_changed")
        previous = DTYPES[value]
    return previous


def decode_pcm(value: object, dtype: str) -> np.ndarray:
    if not isinstance(value, str) or not value:
        raise ProtocolError("invalid_pcm_base64")
    try:
        data = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ProtocolError("invalid_pcm_base64") from exc
    if len(data) > MAX_PCM_BYTES or len(data) % np.dtype(dtype).itemsize:
        raise ProtocolError("invalid_pcm_length")
    pcm = np.frombuffer(data, dtype=dtype)
    if dtype == "<i2":
        return pcm.astype(np.float32) / np.float32(32768)
    if not np.isfinite(pcm).all() or np.any(np.abs(pcm) > 1):
        raise ProtocolError("invalid_float_audio")
    return pcm


def emit(event_type: str, session_id: str | None = None, **payload: Any) -> None:
    event = {"event_type": event_type, "session_id": session_id, **payload}
    print(json.dumps(event, ensure_ascii=True, allow_nan=False), flush=True)


class Session:
    def __init__(self, model, sid: str, dtype: str | None, silence: np.ndarray):
        self.model = model
        self.sid = sid
        self.dtype = dtype
        self.silence = silence
        self.started = time.perf_counter()
        self.input_samples = self.tail_samples = 0
        self.inference_calls = 0
        self.inference_total = self.inference_max = 0.0
        self.completed: dict[str, int] = {}
        self.sequence = 1
        self.stream = None
        self.latest = ""

    def drain(self) -> str:
        while self.model.is_ready(self.stream):
            then = time.perf_counter()
            self.model.decode_stream(self.stream)
            duration = time.perf_counter() - then
            self.inference_calls += 1
            self.inference_total += duration
            self.inference_max = max(self.inference_max, duration)
        return self.model.get_result(self.stream).strip()

    def snapshot(self, text: str, *, terminal: bool, end: bool = False) -> None:
        if not text or (not terminal and text == self.latest):
            return
        # Results are complete replacements, never incremental text deltas.
        self.latest = text
        emit(
            "final" if end else "partial", self.sid,
            segment_id=f"xasr_{self.sequence:06d}", segment_seq=self.sequence,
            text=text, sample_rate=RATE, authoritative=False,
            partial_semantics="terminal_snapshot" if terminal else "cumulative_snapshot",
            final_source="online_terminal_snapshot" if terminal else None,
        )

    def audio(self, command: dict) -> None:
        # Untagged audio in the existing resident protocol is always float32le.
        self.dtype = audio_dtype(command, self.dtype) or "<f4"
        pcm = decode_pcm(command.get("pcm_base64"), self.dtype)
        if self.stream is None:
            self.stream = self.model.create_stream()
        self.stream.accept_waveform(RATE, pcm)
        self.input_samples += len(pcm)
        self.snapshot(self.drain(), terminal=False)

    def finish_stream(self, end: bool) -> bool:
        if self.stream is None:
            return False
        # All genuine samples entered accept_waveform in FIFO order before
        # this command. Padding only advances the transducer's right context.
        self.stream.accept_waveform(RATE, self.silence)
        self.tail_samples += len(self.silence)
        self.stream.input_finished()
        text = self.drain()
        self.snapshot(text, terminal=True, end=end)
        self.stream = None
        self.latest = ""
        return bool(text)

    def flush(self, boundary_id: str, *, end: bool = False) -> bool:
        start = time.perf_counter()
        duplicate = boundary_id in self.completed
        emitted = False
        if not duplicate:
            emitted = self.finish_stream(end)
            self.completed[boundary_id] = self.sequence
            self.sequence += 1
        seq = self.completed[boundary_id]
        emit(
            "utterance_boundary_complete", self.sid, scope="utterance",
            boundary_id=boundary_id, segment_seq=seq, utterance_index=seq,
            duplicate=duplicate, drain_ms=round((time.perf_counter() - start) * 1000, 2),
            skipped_preview_bytes=0, inference_calls=self.inference_calls,
            inference_max_ms=round(self.inference_max * 1000, 2),
        )
        return emitted

    def close(self, command: dict) -> None:
        abort = command["command"] == "abort_session"
        final = False
        if not abort and (self.stream is not None or "boundary_id" in command):
            boundary = command.get("boundary_id", f"end-{self.sequence:08d}")
            if boundary in self.completed and self.stream is not None:
                raise ProtocolError("end_boundary_conflict")
            final = self.flush(boundary, end=True)
        emit(
            "telemetry", self.sid, **process_info(), input_samples=self.input_samples,
            input_seconds=self.input_samples / RATE, internal_padding_samples=self.tail_samples,
            inference_calls=self.inference_calls,
            inference_total_ms=round(self.inference_total * 1000, 2),
            inference_max_ms=round(self.inference_max * 1000, 2),
            worker_total_ms=round((time.perf_counter() - self.started) * 1000, 2),
        )
        emit(
            "session_aborted" if abort else "session_ended", self.sid, scope="session",
            status="aborted" if abort else "completed", reason=command["command"],
            final_emitted=final,
        )


def validate(command: dict) -> None:
    name = command.get("command")
    if not isinstance(name, str) or name not in FIELDS:
        raise ProtocolError("unknown_command")
    if set(command) - {"command", "session_id"} - FIELDS[name]:
        raise ProtocolError("invalid_command_fields")
    sid = command.get("session_id")
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", sid):
        raise ProtocolError("invalid_session_id")
    if name == "flush_utterance" or "boundary_id" in command:
        token = command.get("boundary_id")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,192}", token):
            raise ProtocolError("invalid_boundary_id")


class Worker:
    def __init__(self, model):
        self.model = model
        self.silence = np.zeros(round(tail_seconds() * RATE), dtype=np.float32)
        self.active: Session | None = None

    def dispatch(self, command: dict) -> None:
        validate(command)
        sid = command["session_id"]
        name = command["command"]
        if name == "start_session":
            if self.active is not None:
                raise ProtocolError("concurrent_session")
            dtype = audio_dtype(command, None)
            self.active = Session(self.model, sid, dtype, self.silence)
            emit("session_started", sid, scope="session", sample_rate=RATE, channels=1,
                 audio_encoding="pcm_s16le" if dtype == "<i2" else "pcm_f32le")
            return
        if self.active is None or sid != self.active.sid:
            raise ProtocolError("session_mismatch")
        if name == "audio":
            self.active.audio(command)
        elif name == "flush_utterance":
            self.active.flush(command["boundary_id"])
        else:
            self.active.close(command)
            self.active = None

    def serve(self) -> None:
        info = process_info()
        if info["torch_loaded"] or info["funasr_loaded"]:
            raise ProtocolError("unexpected_heavy_runtime")
        emit("ready", **info, scope="process", sample_rate=RATE, inference_engine="sherpa-onnx",
             protocol="funasr-resident-jsonl.v1", tail_seconds=len(self.silence) / RATE)
        while line := sys.stdin.buffer.readline(MAX_LINE_BYTES + 1):
            if len(line) > MAX_LINE_BYTES:
                raise ProtocolError("command_too_large")
            try:
                command = json.loads(line.decode("utf-8"))
            except (UnicodeError, ValueError) as exc:
                raise ProtocolError("invalid_json") from exc
            if not isinstance(command, dict):
                raise ProtocolError("invalid_command")
            if command == {"command": "shutdown"}:
                if self.active is not None:
                    raise ProtocolError("shutdown_during_session")
                return
            self.dispatch(command)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--resident", action="store_true", required=True)
    args = parser.parse_args()
    worker = None
    try:
        worker = Worker(load_model(args.model))
        worker.serve()
    except Exception as exc:
        sid = worker.active.sid if worker and worker.active else None
        reason = str(exc) if isinstance(exc, ProtocolError) else "worker_failed"
        emit("error", sid, error_code=reason, message=reason)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

