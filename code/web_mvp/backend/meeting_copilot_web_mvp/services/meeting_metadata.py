from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp.v2_persistence import V2Persistence

from .app_constants import V2_MEETING_TITLE_FORBIDDEN_PATTERN, V2_MEETING_TITLE_MAX_LENGTH


def _live_asr_record_is_finalized(record: dict[str, Any]) -> bool:
    """Accept both raw and normalized end-of-stream persistence events."""
    for event in record.get("events") or []:
        if event.get("event_type") == "end_of_stream":
            return True
        if event.get("event_type") != "evaluation_summary":
            continue
        payload = event.get("payload") or {}
        try:
            if int(payload.get("end_of_stream_event_count") or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _validated_v2_meeting_title(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("title must be a string")
    if V2_MEETING_TITLE_FORBIDDEN_PATTERN.search(value):
        raise ValueError("title contains path-unsafe or control characters")
    normalized = " ".join(value.split())
    if not normalized:
        raise ValueError("title must not be empty")
    if len(normalized) > V2_MEETING_TITLE_MAX_LENGTH:
        raise ValueError(f"title must not exceed {V2_MEETING_TITLE_MAX_LENGTH} characters")
    return normalized


def _v2_snapshot_with_meeting_metadata(
    persistence: V2Persistence,
    meeting_id: str,
    *,
    segment_limit: int = 500,
) -> dict[str, Any]:
    snapshot = persistence.get_snapshot(meeting_id, segment_limit=segment_limit)
    try:
        meeting = persistence.get_meeting(meeting_id)
    except KeyError:
        return snapshot
    return {
        **snapshot,
        "title": meeting["title"],
        "title_source": meeting["title_source"],
        "updated_at_ms": meeting["updated_at_ms"],
    }
