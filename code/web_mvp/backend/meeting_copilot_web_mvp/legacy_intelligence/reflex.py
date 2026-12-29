from __future__ import annotations

import time
from typing import Any, Mapping, Sequence

from .paragraphs import CoachCandidateEvent
from .provenance import _with_coach_provenance
from .reflex_evidence import (
    _LOCAL_REFLEX_BLOCKING_CANDIDATES,
    _LOCAL_REFLEX_NEXT_STEP_TERMS,
    _local_reflex_candidate_types,
    _local_reflex_clarity_evidence,
    _local_reflex_closing_fragment,
    _local_reflex_execution_gap_evidence,
    _local_reflex_pending_question_evidence,
    _local_reflex_strong_objection,
    _validated_local_reflex_intervention,
)
from .request import RealtimeIntelligenceRequest
from .responses import CoachIntervention


def _blocked_reflex(candidate_types, request, allow_pending_question):
    blocking_types = candidate_types & _LOCAL_REFLEX_BLOCKING_CANDIDATES
    if blocking_types:
        # Natural language often combines an explicit owner gap with a
        # follow-up request (which also routes as ``question_pending``). The
        # owner gap is the higher-signal, fact-grounded local safety reflex;
        # other blocking candidates must still suppress it.
        explicit_owner_gap = _local_reflex_execution_gap_evidence(request)
        if not (
            blocking_types == {"question_pending"}
            and "missing_next_step" in candidate_types
            and explicit_owner_gap is not None
        ) and not (allow_pending_question and blocking_types == {"question_pending"}):
            return True
    return False


def _reflex_validity(now_ms):
    if now_ms is None:
        resolved_now_ms = int(time.time() * 1_000)
    elif isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms < 0:
        raise ValueError("now_ms must be a non-negative integer")
    else:
        resolved_now_ms = now_ms
    valid_until_ms = resolved_now_ms + 90_000
    return valid_until_ms


def _reflex_objection(candidate_types, request, valid_until_ms):
    intervention: CoachIntervention | None = None
    if "objection_detected" in candidate_types:
        objection = _local_reflex_strong_objection(request)
        if objection is not None:
            paragraph, quote = objection
            intervention = _validated_local_reflex_intervention(
                request=request,
                local_reflex_kind="strong_objection",
                event_type="discovery_gap",
                title="先理解反对条件",
                recommendation="我听到了明确反对。你最担心的风险是什么，什么条件下可以继续？",
                reason="对方刚刚明确表达反对，需要先确认担心的风险和继续条件。",
                evidence_ids=(paragraph.id,),
                evidence_quote=quote,
                urgency="high",
                valid_until_ms=valid_until_ms,
            )
        else:
            # Weak, ambiguous, historical, or non-remote objections remain Pi
            # work. A lower-priority local close/clarity card must not hide them.
            return None, True
    blocked = False
    return intervention, blocked


def _reflex_execution(intervention, candidate_types, request, valid_until_ms):
    if intervention is None and "missing_next_step" in candidate_types:
        explicit_gap = _local_reflex_execution_gap_evidence(request)
        if explicit_gap is not None:
            paragraph, quote = explicit_gap
            intervention = _validated_local_reflex_intervention(
                request=request,
                local_reflex_kind="missing_next_step",
                event_type="execution_gap",
                title="先补齐执行责任",
                recommendation="先确认一下：谁负责推进、谁负责验收、什么时候回看？",
                reason="原文明确表示执行责任或验收责任尚未闭环。",
                evidence_ids=(paragraph.id,),
                evidence_quote=quote,
                urgency="high",
                valid_until_ms=valid_until_ms,
            )
        else:
            fresh_text = " ".join(item.text.casefold() for item in request.new_paragraphs)
            if not any(term in fresh_text for term in _LOCAL_REFLEX_NEXT_STEP_TERMS):
                for paragraph in reversed(request.new_paragraphs):
                    quote = _local_reflex_closing_fragment(paragraph.text)
                    if quote is None:
                        continue
                    intervention = _validated_local_reflex_intervention(
                        request=request,
                        local_reflex_kind="missing_next_step",
                        event_type="execution_gap",
                        title="收口前补齐执行信息",
                        recommendation="先确认一下：下一步是什么、谁来负责、什么时候回看？",
                        reason="对话正在收尾，但还没有明确下一步。",
                        evidence_ids=(paragraph.id,),
                        evidence_quote=quote,
                        urgency="high",
                        valid_until_ms=valid_until_ms,
                    )
                    break
    return intervention


def _reflex_pending(intervention, allow_pending_question, candidate_types, request, valid_until_ms):
    if intervention is None and allow_pending_question and "question_pending" in candidate_types:
        pending_question = _local_reflex_pending_question_evidence(request)
        if pending_question is not None:
            paragraph, quote = pending_question
            intervention = _validated_local_reflex_intervention(
                request=request,
                local_reflex_kind="pending_question",
                event_type="question_to_user",
                title="先回应这个问题",
                recommendation="先直接回应这个问题，并说明当前结论。",
                reason="原文包含待回应的问题，先给出明确回应。",
                evidence_ids=(paragraph.id,),
                evidence_quote=quote,
                urgency="high",
                valid_until_ms=valid_until_ms,
            )
    return intervention


def _reflex_clarity(intervention, candidate_types, request, valid_until_ms):
    if intervention is None:
        clarity_type = next(
            (item for item in ("repetition", "monologue_duration") if item in candidate_types),
            None,
        )
        if clarity_type is not None:
            clarity = _local_reflex_clarity_evidence(request, event_type=clarity_type)
            if clarity is not None:
                evidence_ids, evidence_quote = clarity
                intervention = _validated_local_reflex_intervention(
                    request=request,
                    local_reflex_kind="communication_clarity",
                    event_type="communication_clarity",
                    title="现在收束核心观点",
                    recommendation="我先收束一下：核心观点是……，依据是……，下一步是……",
                    reason="连续表达尚未收束，此刻用观点、依据和下一步重组表达。",
                    evidence_ids=evidence_ids,
                    evidence_quote=evidence_quote,
                    urgency="medium",
                    valid_until_ms=valid_until_ms,
                )

    return intervention

def build_local_reflex_intervention(
    request: RealtimeIntelligenceRequest,
    candidates: Sequence[CoachCandidateEvent | Mapping[str, Any]],
    *,
    now_ms: int | None = None,
    allow_pending_question: bool = False,
) -> dict[str, Any] | None:
    """Build one deterministic, fact-free coaching reflex without a Provider call.

    This is intentionally narrower than the Pi routing gate. It only handles an
    explicit close without a next step, an already risk-gated clarity episode,
    or a current unresolved strong objection from system audio. The optional
    pending-question path is reserved for a post-Pi-timeout fallback; callers
    must opt in explicitly so a normal local pass cannot swallow a higher-value
    Pi candidate.
    """

    if not isinstance(request, RealtimeIntelligenceRequest):
        raise TypeError("request must be a RealtimeIntelligenceRequest")
    if isinstance(candidates, (str, bytes)) or not isinstance(candidates, Sequence):
        raise TypeError("candidates must be a sequence")
    valid_until_ms = _reflex_validity(now_ms)

    candidate_types = _local_reflex_candidate_types(candidates)
    if _blocked_reflex(candidate_types, request, allow_pending_question):
        return None

    intervention, blocked = _reflex_objection(candidate_types, request, valid_until_ms)
    if blocked:
        return None

    intervention = _reflex_execution(intervention, candidate_types, request, valid_until_ms)

    intervention = _reflex_pending(intervention, allow_pending_question, candidate_types, request, valid_until_ms)

    intervention = _reflex_clarity(intervention, candidate_types, request, valid_until_ms)

    if intervention is None:
        return None
    return _with_coach_provenance(
        {
            "intervention": intervention,
            "source": "local_reflex",
            "runtime_requested": "local_reflex",
            "runtime_used": "local_reflex",
            "local_reflex_kind": intervention.local_reflex_kind,
            "llm_called": False,
            "llm_call_status": "not_called",
            "pi_provider_attempted": False,
            "valid_until_ms": valid_until_ms,
        },
        request=request,
        origin="local_reflex",
        status="intervention",
    )
