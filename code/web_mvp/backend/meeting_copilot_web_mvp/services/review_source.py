"""Render one immutable review input without rewriting ASR evidence."""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from ..repositories.errors import ReviewSourceChangedError
from .derivation_policy import _recompute_asr_semantic_quality
from .live_history import _persist_asr_live_record_fields


def generation_record(context, session_id, mode, persist_result=True, source=None):
    record = context._get_asr_live_record_for_derivation(session_id, persist_quality=persist_result)
    if mode == "enabled" and persist_result and context.v2_persistence is not None:
        source = context.v2_persistence.capture_completed_source(session_id)
    if source is None:
        return record, None
    if not source["segments"]:
        raise HTTPException(
            status_code=409,
            detail=f"ASR live session {session_id} is not eligible for enabled LLM execution; blockers: empty_transcript",
        )
    return project_generation_source(record, source), source["hash"]


def publish_direct_result(context, record, source_hash, **fields):
    if source_hash is None:
        _persist_asr_live_record_fields(context.asr_live_repo, record, **fields)
        return
    try:
        context.v2_persistence.publish_direct_review(record["session_id"], source_hash, **fields)
    except ReviewSourceChangedError as exc:
        raise HTTPException(status_code=409, detail={
            "error": "review_source_changed", "message": "会议文字已更新，请使用最新版本重新生成。",
        }) from exc


def project_generation_source(record: dict[str, Any], source: dict[str, Any]):
    # Keep provenance, transport and provider policy intact. Only the effective
    # text is replaced. Old ASR revisions must not be applied to the new draft.
    events = [
        {
            "event_type": "transcript_final",
            "id": f"review:{index}",
            "payload": {"segment_id": item["segment_id"], "text": item["text"], "normalized_text": item["text"]},
        }
        for index, item in enumerate(source["segments"])
        if item["text"].strip()
    ]
    return _recompute_asr_semantic_quality({**record, "events": events})
