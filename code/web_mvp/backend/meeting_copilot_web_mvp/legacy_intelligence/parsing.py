from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp.realtime_transcript_correction import correction_is_safe

from .request import RealtimeIntelligenceRequest
from .responses import FollowUp, ParagraphRevision, StateChange, TopicUpdate
from .rules import (
    _STATE_KINDS,
    _STATE_OPERATIONS,
    _TOPIC_OPERATIONS,
    _URGENCY_VALUES,
    MAX_PARAGRAPH_CHARACTERS,
)
from .validation import (
    IntelligenceResponseValidationError,
    _normalize_for_evidence,
    _optional_response_text,
    _required_array,
    _required_object,
    _required_response_text,
    _response_confidence,
    _response_non_negative_integer,
    _response_positive_integer,
)


def _parse_paragraph_revision(
    value: Any,
    *,
    request: RealtimeIntelligenceRequest,
    index: int,
) -> ParagraphRevision:
    field = f"paragraph_revisions[{index}]"
    item = _required_object(value, field)
    target_id = _required_response_text(item.get("target_id"), f"{field}.target_id", maximum=200)
    if target_id not in request.writable_paragraph_ids:
        raise IntelligenceResponseValidationError(
            f"{field}.target_id does not reference a writable new paragraph",
            category="stale",
        )
    paragraph = request.paragraphs_by_id[target_id]
    expected_revision = _response_positive_integer(
        item.get("expected_revision"),
        f"{field}.expected_revision",
    )
    if expected_revision != paragraph.revision:
        raise IntelligenceResponseValidationError(
            f"{field} targets a stale paragraph revision",
            category="stale",
        )
    corrected_text = _required_response_text(
        item.get("corrected_text"),
        f"{field}.corrected_text",
        maximum=MAX_PARAGRAPH_CHARACTERS,
    )
    change_count = _response_non_negative_integer(item.get("change_count"), f"{field}.change_count")
    changed = _normalize_for_evidence(corrected_text) != _normalize_for_evidence(paragraph.text)
    if changed != (change_count > 0):
        raise IntelligenceResponseValidationError(
            f"{field}.change_count does not match the actual text change",
            category="semantic_safety",
        )
    if changed and not correction_is_safe(paragraph.text, corrected_text):
        raise IntelligenceResponseValidationError(
            f"{field}.corrected_text failed the fact-preservation safety gate",
            category="semantic_safety",
        )
    return ParagraphRevision(
        target_id=target_id,
        expected_revision=expected_revision,
        corrected_text=corrected_text,
        change_count=change_count,
        changed=changed,
    )


def _parse_topic_update(
    value: Any,
    *,
    request: RealtimeIntelligenceRequest,
) -> TopicUpdate | None:
    if value is None:
        return None
    item = _required_object(value, "topic_update")
    operation = _required_response_text(item.get("operation"), "topic_update.operation", maximum=20)
    if operation not in _TOPIC_OPERATIONS:
        raise IntelligenceResponseValidationError("topic_update.operation is unsupported")
    if operation == "noop":
        return None
    title = _required_response_text(item.get("title"), "topic_update.title", maximum=160)
    summary = _required_response_text(item.get("summary"), "topic_update.summary", maximum=1_200)
    evidence_ids = _parse_evidence_ids(item.get("evidence_segment_ids"), field="topic_update", request=request)
    evidence_quote = _required_response_text(
        item.get("evidence_quote"),
        "topic_update.evidence_quote",
        maximum=1_000,
    )
    _validate_evidence_quote(
        evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
        field="topic_update.evidence_quote",
    )
    return TopicUpdate(
        operation=operation,
        title=title,
        summary=summary,
        evidence_segment_ids=evidence_ids,
        evidence_quote=evidence_quote,
    )


def _parse_state_change(
    value: Any,
    *,
    request: RealtimeIntelligenceRequest,
    index: int,
) -> StateChange:
    field = f"state_changes[{index}]"
    item = _required_object(value, field)
    kind = _required_response_text(item.get("type"), f"{field}.type", maximum=30)
    if kind not in _STATE_KINDS:
        raise IntelligenceResponseValidationError(f"{field}.type is unsupported")
    operation = _required_response_text(item.get("operation"), f"{field}.operation", maximum=20)
    if operation not in _STATE_OPERATIONS:
        raise IntelligenceResponseValidationError(f"{field}.operation is unsupported")
    if operation == "noop":
        raise IntelligenceResponseValidationError("state change noop must be omitted from state_changes")
    item_id = _required_response_text(item.get("item_id"), f"{field}.item_id", maximum=200)
    content = _required_response_text(item.get("content"), f"{field}.content", maximum=2_000)
    owner = _optional_response_text(item.get("owner"), f"{field}.owner", maximum=200)
    deadline = _optional_response_text(item.get("deadline"), f"{field}.deadline", maximum=200)
    status = _optional_response_text(item.get("status"), f"{field}.status", maximum=80)
    evidence_ids = _parse_evidence_ids(item.get("evidence_segment_ids"), field=field, request=request)
    evidence_quote = _required_response_text(
        item.get("evidence_quote"),
        f"{field}.evidence_quote",
        maximum=1_000,
    )
    _validate_evidence_quote(
        evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
        field=f"{field}.evidence_quote",
    )
    confidence = _response_confidence(item.get("confidence"), f"{field}.confidence")
    return StateChange(
        kind=kind,
        operation=operation,
        item_id=item_id,
        content=content,
        owner=owner,
        deadline=deadline,
        status=status,
        evidence_segment_ids=evidence_ids,
        evidence_quote=evidence_quote,
        confidence=confidence,
    )


def _parse_follow_up(
    value: Any,
    *,
    request: RealtimeIntelligenceRequest,
) -> FollowUp | None:
    if value is None:
        return None
    if value == []:
        return None
    item = _required_object(value, "follow_up")
    question = _required_response_text(item.get("question"), "follow_up.question", maximum=300)
    reason = _required_response_text(item.get("reason"), "follow_up.reason", maximum=500)
    evidence_ids = _parse_evidence_ids(
        item.get("evidence_segment_ids"),
        field="follow_up",
        request=request,
    )
    evidence_quote = _required_response_text(
        item.get("evidence_quote"),
        "follow_up.evidence_quote",
        maximum=1_000,
    )
    _validate_evidence_quote(
        evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
        field="follow_up.evidence_quote",
    )
    urgency = _required_response_text(item.get("urgency"), "follow_up.urgency", maximum=20)
    if urgency not in _URGENCY_VALUES:
        raise IntelligenceResponseValidationError("follow_up.urgency is unsupported")
    return FollowUp(
        question=question,
        reason=reason,
        evidence_segment_ids=evidence_ids,
        evidence_quote=evidence_quote,
        urgency=urgency,
    )


def _parse_evidence_ids(
    value: Any,
    *,
    field: str,
    request: RealtimeIntelligenceRequest,
) -> tuple[str, ...]:
    raw_ids = _required_array(value, f"{field}.evidence_segment_ids")
    if not raw_ids:
        raise IntelligenceResponseValidationError(f"{field}.evidence_segment_ids must not be empty")
    evidence_ids = tuple(
        _required_response_text(item, f"{field}.evidence_segment_ids", maximum=200) for item in raw_ids
    )
    if len(set(evidence_ids)) != len(evidence_ids):
        raise IntelligenceResponseValidationError(f"{field}.evidence_segment_ids contains duplicates")
    unknown = set(evidence_ids) - set(request.paragraphs_by_id)
    if unknown:
        raise IntelligenceResponseValidationError(
            f"{field} references unknown evidence paragraphs",
            category="evidence",
        )
    return evidence_ids


def _validate_evidence_quote(
    quote: str,
    *,
    evidence_ids: tuple[str, ...],
    request: RealtimeIntelligenceRequest,
    field: str,
) -> None:
    quote_lines = tuple(normalized for line in quote.splitlines() if (normalized := _normalize_for_evidence(line)))
    if not quote_lines:
        raise IntelligenceResponseValidationError(
            f"{field} must not be empty",
            category="evidence",
        )
    evidence_texts = tuple(_normalize_for_evidence(request.paragraphs_by_id[item_id].text) for item_id in evidence_ids)
    if not all(any(line in evidence_text for evidence_text in evidence_texts) for line in quote_lines):
        raise IntelligenceResponseValidationError(
            f"{field} is not present in the referenced meeting evidence",
            category="evidence",
        )
