from __future__ import annotations

import time
from typing import Any

from meeting_copilot_web_mvp.review_export import (
    build_transcript_versions,
    export_fact_items,
    export_minutes,
    export_minutes_markdown,
    export_transcript,
    format_meeting_datetime,
    format_meeting_duration,
    transcript_display_line,
    value_text,
)
from meeting_copilot_web_mvp.v2_persistence import REVIEW_DOCUMENT_KINDS, V2Persistence

from .export_download import _v2_complete_transcript


def _v2_export_payload(persistence: V2Persistence, meeting_id: str) -> dict[str, Any]:
    meeting = persistence.get_meeting(meeting_id)
    snapshot = persistence.get_snapshot(meeting_id, segment_limit=1_000)
    source_transcript = _v2_complete_transcript(persistence, meeting_id)
    documents = snapshot.get("documents") or {}
    suggestions = [
        {
            "suggestion_id": item["suggestion_id"],
            "status": item["status"],
            "text": item.get("text") or item.get("draft_text"),
            "feedback": item.get("feedback"),
            "evidence_segment_id": item.get("evidence_segment_id"),
            "evidence_transcript_seq": item.get("evidence_transcript_seq"),
            "committed_at_ms": item.get("committed_at_ms"),
        }
        for item in snapshot["suggestions"]
        if item.get("status") == "committed"
    ]
    review_document_revisions = {
        kind: persistence.list_review_document_revisions(meeting_id, kind, limit=500)
        for kind in sorted(documents)
        if kind in REVIEW_DOCUMENT_KINDS
    }
    payload = {
        "schema_version": "meeting_copilot.meeting_export.v1",
        "exported_at_ms": time.time_ns() // 1_000_000,
        "meeting": meeting,
        "transcript": source_transcript,
        "source_transcript": source_transcript,
        "current_topic": snapshot["current_topic"],
        "open_questions": snapshot["open_questions"],
        "decision_candidates": snapshot["decision_candidates"],
        "action_items": snapshot["action_items"],
        "risks": snapshot["risks"],
        "suggestions": suggestions,
        "minutes": snapshot["minutes"],
        "approach_cards": snapshot["approach_cards"],
        "review_jobs": snapshot["review_jobs"],
        "documents": documents,
        "audio": snapshot["audio"],
        "audit": {
            "meeting_revision": meeting["revision"],
            "latest_event_seq": meeting["latest_seq"],
            "review_document_revisions": review_document_revisions,
        },
    }
    return _finalize_export_payload(payload, snapshot)


def _finalize_export_payload(payload: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
    payload["minutes"] = export_minutes(payload)
    payload["decision_candidates"] = export_fact_items(
        payload,
        kind="decisions",
        key="decisions",
        fallback=snapshot["decision_candidates"],
    )
    payload["action_items"] = export_fact_items(
        payload,
        kind="action_items",
        key="action_items",
        fallback=snapshot["action_items"],
    )
    payload["risks"] = export_fact_items(
        payload,
        kind="risks",
        key="risks",
        fallback=snapshot["risks"],
    )
    payload["transcript"] = export_transcript(payload)
    payload["transcript_versions"] = build_transcript_versions(payload)
    return payload


def _single_line_export_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _export_offset(milliseconds: Any) -> str:
    try:
        total_seconds = max(0, int(milliseconds or 0) // 1_000)
    except (TypeError, ValueError):
        total_seconds = 0
    hours, remainder = divmod(total_seconds, 3_600)
    minutes, seconds = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def _render_v2_export_markdown(payload: dict[str, Any]) -> str:
    meeting = dict(payload["meeting"])
    meeting_id = str(meeting["id"])
    title = _single_line_export_text(meeting.get("title")) or "会议复盘"
    lines = [
        f"# {title}",
        "",
        f"- 会议 ID：`{meeting_id}`",
        f"- 状态：{_single_line_export_text(meeting.get('state')) or 'unknown'}",
        f"- 会议日期：{format_meeting_datetime(meeting)}",
        f"- 会议时长：{format_meeting_duration(meeting)}",
        "",
        "## 会议复盘",
        "",
    ]
    markdown = export_minutes_markdown(payload).strip()
    lines.append(markdown or "会议复盘尚未生成。")

    _append_formal_facts(lines, payload)

    kept = [item for item in payload["suggestions"] if item.get("feedback") == "kept"]
    if kept:
        lines.extend(["", "## 保留的会中建议", ""])
        for item in kept:
            evidence = _single_line_export_text(item.get("evidence_segment_id"))
            suffix = f"（依据：`{evidence}`）" if evidence else ""
            lines.append(f"- {_single_line_export_text(item.get('text'))}{suffix}")

    lines.extend(["", "## 完整会议文字", ""])
    transcript = export_transcript(payload)
    if transcript:
        for segment in transcript:
            lines.append(f"- {transcript_display_line(segment)}")
    else:
        lines.append("暂无会议文字。")
    return "\n".join(lines).rstrip() + "\n"


def _append_formal_facts(lines: list[str], payload: dict[str, Any]) -> None:
    formal_facts = (
        (
            "决策候选",
            export_fact_items(
                payload, kind="decisions", key="decisions", fallback=payload.get("decision_candidates") or []
            ),
        ),
        (
            "行动项",
            export_fact_items(
                payload, kind="action_items", key="action_items", fallback=payload.get("action_items") or []
            ),
        ),
        ("风险", export_fact_items(payload, kind="risks", key="risks", fallback=payload.get("risks") or [])),
    )
    for heading, facts in formal_facts:
        if not facts:
            continue
        lines.extend(["", f"## {heading}", ""])
        for fact in facts:
            evidence = fact.get("evidence") or {} if isinstance(fact, dict) else {}
            evidence_id = _single_line_export_text(
                evidence.get("segment_id") if isinstance(evidence, dict) else None
            ) or _single_line_export_text(fact.get("evidence_segment_id") if isinstance(fact, dict) else None)
            details = (
                [f"状态：{_single_line_export_text(fact.get('status')) or 'candidate'}"]
                if isinstance(fact, dict)
                else ["状态：candidate"]
            )
            if isinstance(fact, dict) and fact.get("owner") is not None:
                details.append(f"负责人：{_single_line_export_text(fact.get('owner'))}")
            if isinstance(fact, dict) and fact.get("deadline") is not None:
                details.append(f"截止：{_single_line_export_text(fact.get('deadline'))}")
            if isinstance(fact, dict) and fact.get("mitigation") is not None:
                details.append(f"缓解：{_single_line_export_text(fact.get('mitigation'))}")
            if evidence_id:
                details.append(f"依据：`{evidence_id}`")
            lines.append(f"- {value_text(fact, 'text', 'item')}（{'；'.join(details)}）")
