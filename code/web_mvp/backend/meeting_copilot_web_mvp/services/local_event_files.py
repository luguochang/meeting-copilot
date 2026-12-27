from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .app_constants import (
    LOCAL_ASR_EVENT_TYPES,
    LOCAL_ASR_EVENTS_APPROVED_ROOT,
    LOCAL_ASR_EVENTS_FORBIDDEN_PATH_LABELS,
    LOCAL_ASR_FILE_SAFETY_FLAGS,
    LOCAL_ASR_LIVE_EVENT_TYPES,
    REPO_ROOT,
)


def _path_has_suffix_parts(path: Path, suffix_parts: tuple[str, ...]) -> bool:
    parts = path.parts
    width = len(suffix_parts)
    return any(parts[index : index + width] == suffix_parts for index in range(len(parts) - width + 1))


def _local_asr_events_read_path(events_path: Path) -> Path:
    return events_path if events_path.is_absolute() else REPO_ROOT / events_path


def _repo_relative_path(path: Path) -> Path | None:
    if not path.is_absolute():
        return path
    try:
        return path.resolve(strict=False).relative_to(REPO_ROOT.resolve(strict=False))
    except ValueError:
        return None


def _is_under_local_asr_events_root(path: Path) -> bool:
    relative = _repo_relative_path(path)
    if relative is None:
        return False
    path_text = relative.as_posix()
    return path_text == LOCAL_ASR_EVENTS_APPROVED_ROOT or path_text.startswith(f"{LOCAL_ASR_EVENTS_APPROVED_ROOT}/")


def _forbidden_local_asr_events_path_errors_for(path: Path) -> list[str]:
    errors: list[str] = []
    for label, suffix_parts in LOCAL_ASR_EVENTS_FORBIDDEN_PATH_LABELS:
        if _path_has_suffix_parts(path, suffix_parts):
            errors.append(f"events path is blocked: {label}")
    return errors


def _validate_local_asr_events_path(events_path: Path) -> list[str]:
    errors = _forbidden_local_asr_events_path_errors_for(events_path)
    resolved = _local_asr_events_read_path(events_path).resolve(strict=False)
    for error in _forbidden_local_asr_events_path_errors_for(resolved):
        if error not in errors:
            errors.append(error)
    if errors:
        return errors
    if not _is_under_local_asr_events_root(events_path) or not _is_under_local_asr_events_root(resolved):
        return ["events path is not under approved ASR events root"]
    return []


def _display_local_asr_events_path(events_path: Path) -> str:
    if _validate_local_asr_events_path(events_path):
        return "<redacted_invalid_path>"
    relative = _repo_relative_path(events_path)
    return relative.as_posix() if relative is not None else "<redacted_invalid_path>"


def _load_local_asr_events(events_path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(_local_asr_events_read_path(events_path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("ASR events file must contain valid JSON") from exc
    except OSError as exc:
        raise OSError("ASR events file could not be read") from exc
    if not isinstance(data, list):
        raise ValueError("ASR events JSON must be a list")
    if not all(isinstance(item, dict) for item in data):
        raise ValueError("ASR events JSON items must be objects")
    return data


def _validate_local_asr_event_contract(streaming_events: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    for event in streaming_events:
        event_type = str(event.get("event_type", ""))
        if event_type not in LOCAL_ASR_EVENT_TYPES:
            errors.append(f"unsupported ASR streaming event_type: {event_type}")
            continue
        event_label = f"ASR {event_type} event"
        if event_type in {"partial", "final", "revision", "error"}:
            segment_id = event.get("segment_id")
            if not isinstance(segment_id, str) or not segment_id.strip():
                errors.append(f"{event_label} missing segment_id")
                continue
        if event_type in {"partial", "final", "revision"}:
            text = event.get("text")
            if not isinstance(text, str) or not text.strip():
                errors.append(f"{event_label} text must be non-empty")
                continue
        if event_type == "revision":
            revision_of = event.get("revision_of")
            if not isinstance(revision_of, str) or not revision_of.strip():
                errors.append("ASR revision event missing revision_of")
                continue
        time_errors = _validate_local_asr_event_timestamps(event, event_label)
        if time_errors:
            errors.extend(time_errors)
            continue
        confidence_error = _validate_local_asr_event_confidence(event, event_label)
        if confidence_error:
            errors.append(confidence_error)
    return errors


def _is_local_asr_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_local_asr_event_timestamps(
    event: dict[str, Any],
    event_label: str,
) -> list[str]:
    errors: list[str] = []
    for field_name in ("start_ms", "end_ms", "received_at_ms"):
        if field_name not in event:
            continue
        value = event.get(field_name)
        if not _is_local_asr_number(value) or float(value) < 0:
            errors.append(f"{event_label} {field_name} must be a non-negative number")
    if errors:
        return errors
    start_ms = event.get("start_ms")
    end_ms = event.get("end_ms")
    received_at_ms = event.get("received_at_ms")
    if _is_local_asr_number(start_ms) and _is_local_asr_number(end_ms):
        if float(end_ms) < float(start_ms):
            return [f"{event_label} end_ms must be greater than or equal to start_ms"]
    if _is_local_asr_number(end_ms) and _is_local_asr_number(received_at_ms):
        if float(received_at_ms) < float(end_ms):
            return [f"{event_label} received_at_ms must be greater than or equal to end_ms"]
    return []


def _validate_local_asr_event_confidence(
    event: dict[str, Any],
    event_label: str,
) -> str | None:
    if "confidence" not in event or event.get("confidence") is None:
        return None
    confidence = event.get("confidence")
    if not _is_local_asr_number(confidence):
        return f"{event_label} confidence must be between 0 and 1"
    if not 0 <= float(confidence) <= 1:
        return f"{event_label} confidence must be between 0 and 1"
    return None


def _local_asr_input_event_counts(streaming_events: list[dict[str, Any]]) -> dict[str, int]:
    counts = {event_type: 0 for event_type in LOCAL_ASR_EVENT_TYPES}
    for event in streaming_events:
        event_type = str(event.get("event_type", ""))
        if event_type in counts:
            counts[event_type] += 1
    return counts


def _local_asr_live_event_counts(live_events: list[dict[str, Any]]) -> dict[str, int]:
    counts = {event_type: 0 for event_type in LOCAL_ASR_LIVE_EVENT_TYPES}
    for event in live_events:
        event_type = str(event.get("event_type", ""))
        counts[event_type] = counts.get(event_type, 0) + 1
    return counts


def _local_asr_llm_statuses(live_events: list[dict[str, Any]]) -> list[str]:
    statuses: set[str] = set()
    for event in live_events:
        payload = event.get("payload", {})
        if isinstance(payload, dict) and isinstance(payload.get("llm_call_status"), str):
            statuses.add(payload["llm_call_status"])
    return sorted(statuses)


def _local_asr_event_file_error_detail(
    *,
    ingest_status: str,
    events_path: Path,
    provider: str,
    session_id: str,
    validation_errors: list[str],
    input_event_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    return {
        "ingest_mode": "local_asr_event_file",
        "ingest_status": ingest_status,
        "events_path": _display_local_asr_events_path(events_path),
        "provider": provider,
        "session_id": session_id,
        "input_event_counts": input_event_counts or {event_type: 0 for event_type in LOCAL_ASR_EVENT_TYPES},
        "validation_errors": validation_errors,
        **LOCAL_ASR_FILE_SAFETY_FLAGS,
    }
