from __future__ import annotations

from typing import Any, Mapping

from meeting_copilot_web_mvp.coach_skills import coach_skill_event_types
from meeting_copilot_web_mvp.participation_contract import PARTICIPATION_PROFILE, participation_fields

from .coaching_package import _parse_structured_coaching_package
from .grounding import _validate_coach_claim_grounding
from .parsing import _parse_evidence_ids, _validate_evidence_quote
from .request import RealtimeIntelligenceRequest
from .responses import CoachIntervention
from .rules import _COACH_EVENT_TYPES, _URGENCY_VALUES
from .validation import (
    IntelligenceResponseValidationError,
    _decode_json_object,
    _normalize_for_evidence,
    _required_object,
    _required_response_text,
    _response_alias_text,
    _response_confidence,
)


def _coach_payload(content):
    payload = _decode_json_object(content)
    unexpected = set(payload) - {"intervention"}
    if unexpected:
        raise IntelligenceResponseValidationError(
            f"coach response contains unsupported fields: {', '.join(sorted(unexpected))}"
        )
    return payload


def _coach_card_evidence(value, request):
    item = _required_object(value, "intervention")
    event_type = _required_response_text(item.get("event_type"), "intervention.event_type", maximum=40)
    allowed_types = _COACH_EVENT_TYPES if request.coach_profile == PARTICIPATION_PROFILE else coach_skill_event_types(request.coach_skill_id)
    if event_type not in allowed_types:
        raise IntelligenceResponseValidationError("intervention.event_type is unsupported")
    evidence_ids = _parse_evidence_ids(
        item.get("evidence_segment_ids"),
        request=request,
        field="intervention",
    )
    evidence_quote = _required_response_text(
        item.get("evidence_quote"),
        "intervention.evidence_quote",
        maximum=1_000,
    )
    _validate_evidence_quote(
        evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
        field="intervention.evidence_quote",
    )
    if (
        event_type == "communication_clarity"
        and len([line for line in evidence_quote.splitlines() if _normalize_for_evidence(line)]) < 2
    ):
        raise IntelligenceResponseValidationError(
            "communication_clarity requires two verbatim evidence fragments",
            category="evidence",
        )
    urgency = _required_response_text(item.get("urgency"), "intervention.urgency", maximum=20)
    if urgency not in _URGENCY_VALUES:
        raise IntelligenceResponseValidationError("intervention.urgency is unsupported")
    return item, event_type, evidence_ids, evidence_quote, urgency


def _coach_card_copy(request, item, evidence_quote, evidence_ids):
    current_answer = (
        request.rolling_state.get("current_answer")
        if isinstance(request.rolling_state, Mapping)
        else None
    )
    is_deep_answer_card = (
        request.trigger_type in {"user_request", "task_due", "answer_ready"}
        and isinstance(current_answer, Mapping)
        and bool(str(current_answer.get("answer") or "").strip())
    )
    recommendation = _response_alias_text(
        item,
        primary_key="recommendation",
        alias_keys=("say_this", "sayThis"),
        field="intervention.recommendation",
        alias_field="intervention.say_this",
        maximum=800 if is_deep_answer_card else 300 if request.coach_profile == PARTICIPATION_PROFILE else 120,
    )
    if len(recommendation) < 8:
        raise IntelligenceResponseValidationError("intervention.recommendation is too short")
    title = _required_response_text(item.get("title"), "intervention.title", maximum=80)
    reason = _response_alias_text(
        item,
        primary_key="reason",
        alias_keys=("why_now", "whyNow"),
        field="intervention.reason",
        alias_field="intervention.why_now",
        maximum=300,
    )
    _validate_coach_claim_grounding(
        title=title,
        recommendation=recommendation,
        reason=reason,
        evidence_quote=evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
    )
    return title, recommendation, reason


def _coach_card_contribution(item, request, title, recommendation, evidence_quote, evidence_ids):
    confidence = _response_confidence(item.get("confidence"), "intervention.confidence")
    try:
        contribution = participation_fields(item, request)
    except ValueError as exc:
        raise IntelligenceResponseValidationError(str(exc), category="evidence") from exc
    direct_proposal = (
        request.request_metadata.get("automatic_direct") is True
        and request.request_metadata.get("proposal_contract") == "participation_proposal.v2"
    )
    if contribution.get("assumptions") and direct_proposal:
        # These are explicitly unknown conditions, not verified source facts.
        # Mark them once at the host boundary instead of guessing whether a
        # Chinese state word turns a hypothesis into a factual assertion.
        contribution["assumptions"] = [f"需要核对：{value}" for value in contribution["assumptions"]]
    elif contribution.get("assumptions"):
        _validate_coach_claim_grounding(
            title=title, recommendation=recommendation,
            reason="\n".join(contribution["assumptions"]),
            evidence_quote=evidence_quote, evidence_ids=evidence_ids, request=request, reason_field="assumptions",
        )
    return confidence, contribution

def parse_realtime_coach_response(
    content: Any,
    *,
    request: RealtimeIntelligenceRequest,
) -> CoachIntervention | None:
    payload = _coach_payload(content)
    value = payload.get("intervention")
    if value is None:
        return None
    item, event_type, evidence_ids, evidence_quote, urgency = _coach_card_evidence(value, request)
    title, recommendation, reason = _coach_card_copy(request, item, evidence_quote, evidence_ids)
    confidence, contribution = _coach_card_contribution(
        item, request, title, recommendation, evidence_quote, evidence_ids,
    )
    coaching_package = _parse_structured_coaching_package(
        item.get("coaching_package"),
        request=request,
        title=title,
        recommendation=recommendation,
        reason=reason,
        evidence_ids=evidence_ids,
        evidence_quote=evidence_quote,
        confidence=confidence,
    )
    return CoachIntervention(
        event_type=event_type,
        title=title,
        recommendation=recommendation,
        reason=reason,
        evidence_segment_ids=evidence_ids,
        evidence_quote=evidence_quote,
        urgency=urgency,
        confidence=confidence,
        coaching_package=coaching_package,
        source_evidence=tuple(request.document_evidence),
        **contribution,
    )
