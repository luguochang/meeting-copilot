from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp.v2_persistence import INTELLIGENCE_MAX_BATCH_SEGMENTS, V2Persistence

from .export_download import _v2_complete_transcript


def _v2_intelligence_batch_segments(
    persistence: V2Persistence,
    job: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    meeting_id = str(job["meeting_id"])
    target_seq = int(job.get("input_transcript_seq") or 0)
    trigger_type = str(job.get("trigger_type") or "delta").strip()
    all_segments = _v2_complete_transcript(persistence, meeting_id)
    if trigger_type == "task_due":
        reference_seq = int(job.get("trigger_reference_seq") or target_seq)
        new_segments = [
            segment for segment in all_segments if reference_seq < int(segment.get("transcript_seq") or 0) <= target_seq
        ][-INTELLIGENCE_MAX_BATCH_SEGMENTS:]
        context = [segment for segment in all_segments if int(segment.get("transcript_seq") or 0) <= reference_seq][-3:]
        return new_segments, context
    if trigger_type in {"user_request", "answer_ready", "discussion_update"}:
        # An explicit coach request is evaluated against the current meeting
        # snapshot rather than a fresh transcript delta. A request bound to an
        # Answer must retain the transcript window that produced that Answer;
        # later speech must not evict its host-bound evidence before the Pi
        # bridge validates the request. Generic user requests already point at
        # the latest transcript sequence, so the same bounded rule applies.
        return [], [segment for segment in all_segments if int(segment.get("transcript_seq") or 0) <= target_seq][-3:]
    terminal_statuses = {"succeeded", "failed", "cancelled"}
    previous_batch_end = max(
        (
            int(candidate.get("input_transcript_seq") or 0)
            for candidate in persistence.list_jobs(meeting_id=meeting_id)
            if candidate.get("kind") == "intelligence"
            and candidate.get("id") != job.get("id")
            and candidate.get("status") in terminal_statuses
            and int(candidate.get("input_transcript_seq") or 0) < target_seq
        ),
        default=0,
    )
    new_segments = [
        segment
        for segment in all_segments
        if previous_batch_end < int(segment.get("transcript_seq") or 0) <= target_seq
    ][-INTELLIGENCE_MAX_BATCH_SEGMENTS:]
    if not new_segments:
        return [], []
    first_seq = int(new_segments[0].get("transcript_seq") or 0)
    context = [segment for segment in all_segments if int(segment.get("transcript_seq") or 0) < first_seq][-3:]
    return new_segments, context


def _v2_intelligence_role_hint(source_track: Any) -> str:
    normalized = str(source_track or "").strip()
    if normalized == "system_audio":
        return "remote_mix"
    if normalized == "microphone":
        return "self_or_room"
    return "unknown"


def _v2_intelligence_source_track(source_track: Any) -> str:
    normalized = str(source_track or "").strip()
    return normalized if normalized in {"microphone", "system_audio"} else "unknown"


def _v2_intelligence_semantic_windows(
    persistence: V2Persistence,
    *,
    meeting_id: str,
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Project existing semantic paragraphs into bounded, source-aware LLM windows.

    Segment ids remain the evidence contract. Windows are understanding-only
    context so the durable projection can continue validating original quotes.
    """

    selected = {str(segment.get("segment_id") or ""): segment for segment in segments}
    selected.pop("", None)
    if not selected:
        return []
    windows: list[dict[str, Any]] = []
    for paragraph in persistence.list_semantic_paragraphs(meeting_id).get("paragraphs") or []:
        segment_ids = [
            str(segment_id) for segment_id in paragraph.get("checkpoint_ids") or [] if str(segment_id) in selected
        ]
        if not segment_ids:
            continue
        window_segments = [selected[segment_id] for segment_id in segment_ids]
        source_tracks = list(
            dict.fromkeys(_v2_intelligence_source_track(segment.get("source_track")) for segment in window_segments)
        )
        role_hints = list(
            dict.fromkeys(_v2_intelligence_role_hint(segment.get("source_track")) for segment in window_segments)
        )
        text_lines = [
            f"[{_v2_intelligence_role_hint(segment.get('source_track'))}] "
            f"{str(segment.get('normalized_text') or segment.get('text') or '').strip()}"
            for segment in window_segments
            if str(segment.get("normalized_text") or segment.get("text") or "").strip()
        ]
        if not text_lines:
            continue
        windows.append(
            {
                "id": str(paragraph.get("paragraph_id") or ""),
                "text": "\n".join(text_lines),
                "revision": int(paragraph.get("revision") or 1),
                "start_ms": window_segments[0].get("started_at_ms"),
                "end_ms": window_segments[-1].get("ended_at_ms"),
                "status": str(paragraph.get("status") or "active"),
                "segment_ids": segment_ids,
                "source_tracks": source_tracks,
                "role_hints": role_hints,
            }
        )
    return windows[-8:]
