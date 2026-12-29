from __future__ import annotations

import re
from typing import Any, Mapping

from meeting_copilot_web_mvp.participation_contract import PARTICIPATION_PROFILE

from .claims import (
    _asserted_proposal_state_polarities,
    _claim_tokens,
    _normalize_claim_token,
    _number_claim_tokens,
    _owner_assignment_values,
    _state_polarities,
)
from .paragraphs import IntelligenceParagraph
from .request import RealtimeIntelligenceRequest
from .rules import (
    _COACH_MATERIAL_FACT_TERMS,
    _COACH_OWNER_GAP_RE,
    _COACH_TIME_RE,
    _COACH_TOPIC_BOUNDARY_RE,
)
from .validation import IntelligenceResponseValidationError, _normalize_for_evidence


def _mark_participation_unknown_assumptions(value: Any, *, request: RealtimeIntelligenceRequest) -> tuple[Any, list[int]]:
    """Turn an unverified negative assumption into an explicit check, once.

    This never repairs recommendations, facts, positive completed-state claims,
    quantities or owners. Multiple clauses stay strict to avoid masking another
    assertion. The final full parser still validates every field and source.
    """
    if (request.request_metadata.get("automatic_direct") is True
        and request.request_metadata.get("proposal_contract") == "participation_proposal.v2"):
        return value, []
    if request.coach_profile != PARTICIPATION_PROFILE or not isinstance(value, Mapping):
        return value, []
    assumptions = value.get("assumptions")
    if not isinstance(assumptions, list) or len(assumptions) > 4:
        return value, []
    updated = list(assumptions)
    indices: list[int] = []
    for index, assumption in enumerate(assumptions):
        if not isinstance(assumption, str) or not assumption.strip() or len(assumption) > 185:
            continue
        clauses = [c.strip() for c in re.split(r"[，,。；;！？!?\n]+", assumption) if c.strip()]
        if len(clauses) != 1 or _asserted_proposal_state_polarities(assumption) != {"negative"}:
            continue
        updated[index] = "需要核对这项假设：" + assumption
        indices.append(index)
    return ({**value, "assumptions": updated}, indices) if indices else (value, [])


def _material_fact_terms(value: str) -> set[str]:
    normalized = str(value or "").casefold()
    return {term for term in _COACH_MATERIAL_FACT_TERMS if term in normalized}


def _glossary_claim_terms(
    value: str,
    *,
    request: RealtimeIntelligenceRequest,
) -> set[str]:
    normalized = _normalize_claim_token(value)
    return {
        term
        for raw_term in request.glossary
        if len(term := _normalize_claim_token(raw_term)) >= 2 and term in normalized
    }


def _quoted_evidence_paragraphs(
    *,
    evidence_quote: str,
    evidence_ids: tuple[str, ...],
    request: RealtimeIntelligenceRequest,
) -> tuple[IntelligenceParagraph, ...]:
    quote_lines = tuple(
        normalized
        for line in evidence_quote.splitlines()
        if (normalized := _normalize_for_evidence(line))
    )
    return tuple(
        paragraph
        for item_id in evidence_ids
        if (paragraph := request.paragraphs_by_id[item_id])
        and any(line in _normalize_for_evidence(paragraph.text) for line in quote_lines)
    )


def _is_clarification_only_recommendation(value: str) -> bool:
    normalized = _normalize_claim_token(value)
    clarification_cues = (
        "请确认",
        "先确认",
        "直接确认",
        "请核实",
        "先核实",
        "请问",
        "追问",
        "询问",
        "问清",
        "谁",
        "哪位",
        "什么时候",
        "是否",
        "能否",
        "待确认",
        "?",
        "？",
    )
    if not any(cue in normalized for cue in clarification_cues):
        return False
    if _owner_assignment_values(value):
        return False
    return not bool(
        re.search(
            r"(?:我|我们|你|你们|团队).{0,12}(?:承诺|保证|一定(?:完成|交付|上线|发布))",
            str(value or ""),
        )
    )


def _card_contains_material_assertion(
    *values: str,
    request: RealtimeIntelligenceRequest,
) -> bool:
    return any(
        _number_claim_tokens(value)
        or _claim_tokens(_COACH_TIME_RE, value)
        or _owner_assignment_values(value)
        or _state_polarities(value)
        or _material_fact_terms(value)
        or _glossary_claim_terms(value, request=request)
        for value in values
    )


def _coach_topic_clauses(value: str) -> tuple[str, ...]:
    return tuple(
        clause.strip()
        for clause in _COACH_TOPIC_BOUNDARY_RE.split(str(value or ""))
        if clause.strip()
    )


def _validate_coach_relationship_scope(
    *,
    title: str,
    recommendation: str,
    reason: str,
    evidence_quote: str,
    request: RealtimeIntelligenceRequest,
) -> None:
    card_text = "\n".join((title, recommendation, reason))
    if not _COACH_OWNER_GAP_RE.search(card_text):
        return
    card_times = _claim_tokens(_COACH_TIME_RE, card_text)
    card_anchors = _material_fact_terms(card_text) | _glossary_claim_terms(
        card_text,
        request=request,
    )
    if not card_times or not card_anchors:
        return

    clauses = _coach_topic_clauses(evidence_quote)
    for deadline in card_times:
        scoped = any(
            deadline in _claim_tokens(_COACH_TIME_RE, clause)
            and bool(_COACH_OWNER_GAP_RE.search(clause))
            and bool(
                card_anchors
                & (
                    _material_fact_terms(clause)
                    | _glossary_claim_terms(clause, request=request)
                )
            )
            for clause in clauses
        )
        if not scoped:
            raise IntelligenceResponseValidationError(
                "coach intervention moves a deadline across unrelated evidence clauses: deadline_scope",
                category="semantic_safety",
            )
