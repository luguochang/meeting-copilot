from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from .discourse import _coach_clarity_candidate_specs
from .grounding import _validate_coach_claim_grounding
from .paragraphs import CoachCandidateEvent, IntelligenceParagraph
from .parsing import _validate_evidence_quote
from .request import RealtimeIntelligenceRequest
from .responses import CoachIntervention
from .signals import (
    _explicit_execution_gap_signal,
    _pending_question_signal,
    _resolved_objection_signal,
)
from .validation import _normalize_for_evidence

_LOCAL_REFLEX_BLOCKING_CANDIDATES = frozenset(
    {
        "question_pending",
        "commitment_without_condition",
        "goal_at_risk",
        "topic_drift",
        "contradiction",
        "decision_readiness",
        "execution_gap",
        "discovery_gap",
        "experiment_gap",
    }
)
_LOCAL_REFLEX_NEXT_STEP_TERMS = (
    "下一步",
    "接下来",
    "负责人",
    "责任人",
    "截止",
    "什么时候",
    "谁来",
    "谁负责",
    "跟进",
    "行动项",
    "会后",
    "回看",
)
_LOCAL_REFLEX_STRONG_OBJECTION_TERMS = (
    "不同意",
    "不能接受",
    "不接受",
    "反对",
)


def _local_reflex_candidate_types(
    candidates: Sequence[CoachCandidateEvent | Mapping[str, Any]],
) -> frozenset[str]:
    event_types: set[str] = set()
    for candidate in candidates:
        value = (
            candidate.event_type
            if isinstance(candidate, CoachCandidateEvent)
            else candidate.get("event_type")
            if isinstance(candidate, Mapping)
            else None
        )
        normalized = str(value or "").strip()
        if normalized:
            event_types.add(normalized)
    return frozenset(event_types)


def _local_reflex_closing_fragment(text: str) -> str | None:
    for clause in re.split(r"[\n。！？!?;；]+", str(text or "")):
        stripped = clause.strip()
        normalized = stripped.casefold()
        if not stripped:
            continue
        if re.search(
            r"(?:就这样|先到这里|先到这|今天到这里|今天到这|先结束|散会)(?:吧|了|为止)?$",
            normalized,
        ):
            return stripped[:500]
    return None


def _local_reflex_execution_gap_evidence(
    request: RealtimeIntelligenceRequest,
) -> tuple[IntelligenceParagraph, str] | None:
    """Return an exact current fragment that explicitly leaves ownership open.

    This is deliberately narrower than the candidate detector: only an
    explicit owner/approver gap can produce an immediate local clarification.
    The reflex never infers who the owner is or invents a date.
    """

    for paragraph in reversed(request.new_paragraphs):
        text = paragraph.text.strip()
        if not text or not _explicit_execution_gap_signal(text.casefold()):
            continue
        for fragment in re.split(r"[\n。！？!?;；]+", text):
            stripped = fragment.strip()
            if stripped and _explicit_execution_gap_signal(stripped.casefold()):
                return paragraph, stripped[:500]
        return paragraph, text[:500]
    return None


def _local_reflex_pending_question_evidence(
    request: RealtimeIntelligenceRequest,
) -> tuple[IntelligenceParagraph, str] | None:
    """Return the newest exact fragment that still contains a question.

    This helper is only used by the explicit post-Pi-timeout fallback. It does
    not infer an answer, owner, or deadline; it simply quotes the unresolved
    question so the UI can ask for a response without pretending that Pi
    completed.
    """

    for paragraph in reversed(request.new_paragraphs):
        text = paragraph.text.strip()
        if not text or not _pending_question_signal(text.casefold()):
            continue
        fragments = [
            fragment.strip()
            for fragment in re.split(r"[\n。！？!?;；]+", text)
            if fragment.strip()
        ]
        for fragment in reversed(fragments):
            if _pending_question_signal(fragment.casefold()):
                return paragraph, fragment[:500]
        return paragraph, text[:500]
    return None


def _local_reflex_strong_objection(
    request: RealtimeIntelligenceRequest,
) -> tuple[IntelligenceParagraph, str] | None:
    historical_terms = ("之前", "此前", "过去", "曾经", "当时", "原来", "一度")
    current_terms = ("现在", "当前", "目前", "今天", "这次", "仍然", "依然")
    resolved_terms = ("已经解决", "已解决", "现在同意", "可以接受", "可以继续", "不再反对")
    for paragraph in reversed(request.new_paragraphs):
        if paragraph.source_track != "system_audio":
            continue
        normalized = paragraph.text.casefold()
        if not any(term in normalized for term in _LOCAL_REFLEX_STRONG_OBJECTION_TERMS):
            continue
        if _resolved_objection_signal(normalized) or any(term in normalized for term in resolved_terms):
            continue
        for fragment in re.split(r"[\n。！？!?;；]+", paragraph.text):
            stripped = fragment.strip()
            normalized_fragment = stripped.casefold()
            if not stripped:
                continue
            for term in _LOCAL_REFLEX_STRONG_OBJECTION_TERMS:
                objection_at = normalized_fragment.find(term)
                if objection_at < 0:
                    continue
                left = normalized_fragment[:objection_at]
                latest_historical = max((left.rfind(item) for item in historical_terms), default=-1)
                latest_current = max((left.rfind(item) for item in current_terms), default=-1)
                if latest_historical > latest_current:
                    continue
                return paragraph, stripped[:500]
    return None


def _local_reflex_clarity_evidence(
    request: RealtimeIntelligenceRequest,
    *,
    event_type: str,
) -> tuple[tuple[str, ...], str] | None:
    for candidate_type, _reason, evidence, _key_paragraphs in _coach_clarity_candidate_specs(request):
        if candidate_type != event_type or not evidence:
            continue
        if len(evidence) >= 2:
            selected = (evidence[0], evidence[-1])
            quote_lines = tuple(item.text.strip()[:450] for item in selected if item.text.strip())
        else:
            selected = evidence
            clauses = tuple(
                clause.strip()[:450]
                for clause in re.split(r"[。！？!?;；，,\n]+", evidence[0].text)
                if len("".join(clause.split())) >= 6
            )
            if event_type == "repetition":
                repeated: dict[str, list[str]] = {}
                for clause in clauses:
                    repeated.setdefault(_normalize_for_evidence(clause).casefold(), []).append(clause)
                quote_lines = next(
                    (
                        (occurrences[0], occurrences[1])
                        for occurrences in repeated.values()
                        if len(occurrences) >= 2
                    ),
                    (),
                )
            else:
                quote_lines = (clauses[0], clauses[-1]) if len(clauses) >= 2 else ()
        if len(quote_lines) < 2:
            continue
        return tuple(dict.fromkeys(item.id for item in selected)), "\n".join(quote_lines)
    return None


def _validated_local_reflex_intervention(
    *,
    request: RealtimeIntelligenceRequest,
    local_reflex_kind: str,
    event_type: str,
    title: str,
    recommendation: str,
    reason: str,
    evidence_ids: tuple[str, ...],
    evidence_quote: str,
    urgency: str,
    valid_until_ms: int,
) -> CoachIntervention:
    _validate_evidence_quote(
        evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
        field="local_reflex.evidence_quote",
    )
    _validate_coach_claim_grounding(
        title=title,
        recommendation=recommendation,
        reason=reason,
        evidence_quote=evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
    )
    return CoachIntervention(
        event_type=event_type,
        title=title,
        recommendation=recommendation,
        reason=reason,
        evidence_segment_ids=evidence_ids,
        evidence_quote=evidence_quote,
        urgency=urgency,
        confidence=1.0,
        origin="local_reflex",
        local_reflex_kind=local_reflex_kind,
        runtime_used="local_reflex",
        pi_provider_attempted=False,
        valid_until_ms=valid_until_ms,
    )
