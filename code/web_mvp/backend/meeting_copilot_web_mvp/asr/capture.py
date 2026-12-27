"""PCM input validation, capture identity and content-free diagnostic projection."""

from __future__ import annotations

import math
import struct
from typing import Any, Mapping

from meeting_copilot_web_mvp.audio_assets import validate_float32_pcm_payload
from meeting_copilot_web_mvp.native_pcm_protocol import PROTOCOL_NAME as NATIVE_PCM_PROTOCOL_NAME
from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmFrame, NativePcmProtocolError, NativePcmV2Decoder


def _source_segment_namespace(audio_source: str | None) -> str | None:
    normalized = str(audio_source or "").strip().lower()
    if normalized in {"tauri_native_mic", "native_microphone_streaming"}:
        return "microphone"
    if normalized in {"tauri_system_audio", "macos_system_audio"}:
        return "system_audio"
    return None


def _native_pcm_decoder(
    *,
    pcm_protocol: str | None,
    native_track_id: str | None,
    native_capture_epoch: int | None,
) -> NativePcmV2Decoder | None:
    normalized_protocol = str(pcm_protocol or "").strip().lower()
    if not normalized_protocol:
        return None
    if normalized_protocol != NATIVE_PCM_PROTOCOL_NAME:
        raise NativePcmProtocolError(
            "native_pcm_version_invalid",
            "本地音频协议版本不受支持，请更新客户端。",
        )
    try:
        return NativePcmV2Decoder(
            expected_track_id=str(native_track_id or ""),
            expected_capture_epoch=int(native_capture_epoch or 0),
        )
    except (TypeError, ValueError) as exc:
        raise NativePcmProtocolError(
            "native_pcm_identity_invalid",
            "本地音频轨道或采集批次无效，请重新开始会议。",
        ) from exc


def _decode_native_pcm_payload(
    payload: bytes,
    *,
    decoder: NativePcmV2Decoder | None,
) -> tuple[bytes, NativePcmFrame | None]:
    if decoder is None:
        return payload, None
    frame = decoder.decode(payload)
    return frame.payload, frame


def _native_pcm_event_identity(frame: NativePcmFrame | None) -> dict[str, Any]:
    if frame is None:
        return {}
    return {
        "pcm_protocol": NATIVE_PCM_PROTOCOL_NAME,
        "source_track": frame.track_id,
        "capture_epoch": frame.capture_epoch,
        "track_sequence": frame.sequence,
        "source_timestamp_ms": frame.timestamp_ms,
    }


# These fields are deliberately limited to timing/counter data.  The
# resident worker diagnostics are exported with the terminal ASR event so a
# replay can prove the boundary ACK causal barrier without exposing command
# payloads, transcript text, or process environment values.
_ASR_DIAGNOSTIC_FIELDS = frozenset(
    {
        "abort",
        "budget_ms",
        "write_queue_depth_at_end",
        "max_write_queue_depth",
        "audio_chunks_enqueued",
        "audio_chunks_written",
        "audio_bytes_enqueued",
        "audio_bytes_written",
        "unprocessed_chunks",
        "sentinel_ms",
        "writer_drain_ms",
        "process_wait_ms",
        "reader_drain_ms",
        "total_ms",
        "deadline_exhausted",
        "writer_stopped",
        "process_reused",
        "boundary_diagnostics",
        "worker",
    }
)
_ASR_BOUNDARY_DIAGNOSTIC_FIELDS = frozenset(
    {
        "boundary_id",
        "status",
        "enqueued_at_ms",
        "ack_received_at_ms",
        "ack_consumed_at_ms",
        "ack_latency_ms",
        "timeout_count",
        "duplicate",
        "utterance_index",
        "drain_ms",
        "skipped_silence_bytes",
        "skipped_preview_bytes",
        "inference_calls",
        "inference_max_ms",
    }
)
_ASR_WORKER_DIAGNOSTIC_FIELDS = frozenset(
    {
        "input_samples",
        "input_seconds",
        "inference_calls",
        "inference_total_ms",
        "inference_max_ms",
        "worker_total_ms",
        "realtime_factor",
    }
)


def _content_free_asr_diagnostics(value: Any) -> dict[str, Any]:
    """Return a JSON-safe, content-free ASR shutdown diagnostic snapshot."""

    if not isinstance(value, Mapping):
        return {}

    def scalar(raw: Any) -> Any:
        if raw is None or isinstance(raw, (bool, int)):
            return raw
        if isinstance(raw, float):
            return raw if math.isfinite(raw) else None
        return None

    result: dict[str, Any] = {}
    for key in _ASR_DIAGNOSTIC_FIELDS:
        raw = value.get(key)
        if key == "boundary_diagnostics":
            if not isinstance(raw, (list, tuple)):
                continue
            boundaries: list[dict[str, Any]] = []
            for item in raw:
                if not isinstance(item, Mapping):
                    continue
                boundary: dict[str, Any] = {}
                for field in _ASR_BOUNDARY_DIAGNOSTIC_FIELDS:
                    converted = scalar(item.get(field))
                    if isinstance(item.get(field), str) and field in {"boundary_id", "status"}:
                        converted = str(item[field])[:192]
                    if converted is not None:
                        boundary[field] = converted
                if boundary.get("boundary_id"):
                    boundaries.append(boundary)
            if boundaries:
                result[key] = boundaries
            continue
        if key == "worker":
            if not isinstance(raw, Mapping):
                continue
            worker = {
                field: converted
                for field in _ASR_WORKER_DIAGNOSTIC_FIELDS
                if (converted := scalar(raw.get(field))) is not None
            }
            if worker:
                result[key] = worker
            continue
        converted = scalar(raw)
        if converted is not None:
            result[key] = converted
    return result


def _source_qualified_streaming_events(
    events: list[dict[str, Any]],
    *,
    audio_source: str | None,
) -> list[dict[str, Any]]:
    namespace = _source_segment_namespace(audio_source)
    if namespace is None:
        return events
    qualified: list[dict[str, Any]] = []
    for event in events:
        copied = dict(event)
        segment_id = str(copied.get("segment_id") or "").strip()
        if segment_id and not segment_id.startswith(f"{namespace}:"):
            copied["source_segment_id"] = str(copied.get("source_segment_id") or segment_id)
            copied["segment_id"] = f"{namespace}:{segment_id}"
        qualified.append(copied)
    return qualified


def _float32_pcm_rms(payload: bytes) -> float:
    usable = validate_float32_pcm_payload(payload)
    if not usable:
        return 0.0
    total = 0.0
    count = 0
    for (sample,) in struct.iter_unpack("<f", usable):
        total += float(sample) * float(sample)
        count += 1
    if count <= 0:
        return 0.0
    return (total / count) ** 0.5


def _float32_pcm_duration_ms(payload: bytes) -> float:
    usable = validate_float32_pcm_payload(payload)
    return (len(usable) / 4) * 1_000 / 16_000
