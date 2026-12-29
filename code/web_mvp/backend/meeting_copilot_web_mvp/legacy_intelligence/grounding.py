from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Mapping

from meeting_copilot_web_mvp.participation_contract import PARTICIPATION_PROFILE

from .claim_scope import (
    _card_contains_material_assertion,
    _glossary_claim_terms,
    _is_clarification_only_recommendation,
    _material_fact_terms,
    _quoted_evidence_paragraphs,
    _validate_coach_relationship_scope,
)
from .claims import (
    _claim_tokens,
    _number_claim_tokens,
    _owner_assignment_values,
    _professional_proposal_number_tokens,
    _proposal_state_assertions,
    _state_polarities,
)
from .paragraphs import _coach_evidence_quality
from .request import RealtimeIntelligenceRequest
from .rules import _COACH_TIME_RE
from .validation import IntelligenceResponseValidationError, _normalize_for_evidence


@dataclass(frozen=True)
class _GroundingFacts:
    deep_answer: bool
    numbers: set[str]
    times: set[str]
    owners: set[str]
    assertions: tuple[tuple[str, str], ...]
    polarities: set[str]
    terms: set[str]
    products: set[str]


def _check_claim_field(value, request, claim_field, facts: _GroundingFacts, violations, claim_fields):
    field_violations: list[str] = []
    number_tokens = (_professional_proposal_number_tokens(value)
                     if request.coach_profile == PARTICIPATION_PROFILE and claim_field == "recommendation"
                     else _number_claim_tokens(value))
    if number_tokens - facts.numbers:
        violations.add("number")
        field_violations.append("number")
    if _claim_tokens(_COACH_TIME_RE, value) - facts.times:
        violations.add("deadline")
        field_violations.append("deadline")
    # A person's name being present in the quote does not establish their
    # ownership.  The exact quote must contain the same assignment relation.
    if _owner_assignment_values(value) - facts.owners:
        violations.add("owner")
        field_violations.append("owner")
    state_assertions = (_proposal_state_assertions(value, allow_future_target=claim_field == "recommendation")
                        if request.coach_profile == PARTICIPATION_PROFILE else ())
    state_claims = ({polarity for polarity, _ in state_assertions}
                    if request.coach_profile == PARTICIPATION_PROFILE else _state_polarities(value))
    if state_claims - facts.polarities:
        violations.add("state")
        field_violations.append("state")
    if request.coach_profile == PARTICIPATION_PROFILE:
        # Neither a completed report nor an unfinished log establishes the
        # state of an order test. Conditional source text is not a fact.
        for polarity, assertion_text in state_assertions:
            assertion = _normalize_for_evidence(assertion_text)
            if not assertion or not any(
                source_polarity == polarity and assertion == _normalize_for_evidence(source_assertion)
                for source_polarity, source_assertion in facts.assertions if source_assertion
            ):
                violations.add("state_subject")
                field_violations.append("state_subject")
                break
    # Deep coaching is explicitly allowed to turn the committed Fast
    # Answer into bounded professional checks such as monitoring,
    # rollback, latency, or load testing. Those generic risk categories
    # are not meeting facts. Realtime cards remain strictly quote-bound,
    # while owners, deadlines, numbers, states, and product names stay
    # evidence-bound for every profile.
    if not facts.deep_answer and request.coach_profile != PARTICIPATION_PROFILE and _material_fact_terms(value) - facts.terms:
        violations.add("material_term")
        field_violations.append("material_term")
    if _glossary_claim_terms(value, request=request) - facts.products:
        violations.add("product_name")
        field_violations.append("product_name")
    if field_violations:
        claim_fields[claim_field] = field_violations


def _grounding_facts(request, evidence_quote):
    project_state = request.knowledge_context.get("project_state") or {}
    grounding_text = "\n".join((evidence_quote, *(str(item.get("quote") or "") for item in request.document_evidence),
        *(str(item.get(key) or "") for item in project_state.get("items", []) for key in ("text", "owner", "due"))))
    current_answer = (
        request.rolling_state.get("current_answer")
        if isinstance(request.rolling_state, Mapping)
        else None
    )
    is_deep_answer_card = (
        request.trigger_type in {"answer_ready", "user_request", "task_due"}
        and isinstance(current_answer, Mapping)
        and str(current_answer.get("answer") or "").strip()
    )
    # A previous AI answer is useful for avoiding repetition, but it cannot
    # establish a number, deadline, owner, completed state, or product fact.
    # Deep cards may propose generic professional checks below; hard facts
    # remain bound to the exact, version-validated source quote.

    evidence_numbers = _number_claim_tokens(grounding_text)
    evidence_times = _claim_tokens(_COACH_TIME_RE, grounding_text)
    evidence_owners = _owner_assignment_values(grounding_text)
    evidence_assertions = _proposal_state_assertions(grounding_text) if request.coach_profile == PARTICIPATION_PROFILE else ()
    evidence_polarities = ({polarity for polarity, assertion in evidence_assertions if assertion}
                          if request.coach_profile == PARTICIPATION_PROFILE else _state_polarities(grounding_text))
    evidence_terms = _material_fact_terms(grounding_text)
    evidence_products = _glossary_claim_terms(grounding_text, request=request)
    return _GroundingFacts(
        bool(is_deep_answer_card), evidence_numbers, evidence_times, evidence_owners,
        evidence_assertions, evidence_polarities, evidence_terms, evidence_products,
    )


def _validate_claim_scope(request, recommendation, title, reason, evidence_quote):
    if request.coach_profile == PARTICIPATION_PROFILE and not re.search(
        r"[?？]|可以|建议|考虑|如果|是否|能否|需要核对|待确认|不确定|\b(?:could|should|consider|if|suggest)\b",
        recommendation, re.IGNORECASE,
    ):
        raise IntelligenceResponseValidationError(
            "professional contribution must express a proposal or question, not an unsupported project fact",
            category="semantic_safety",
        )

    _validate_coach_relationship_scope(
        title=title,
        recommendation=recommendation,
        reason=reason,
        evidence_quote=evidence_quote,
        request=request,
    )


def _check_provisional_evidence(evidence_quote, evidence_ids, request, recommendation, title, reason):
    quoted_paragraphs = _quoted_evidence_paragraphs(
        evidence_quote=evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
    )
    provisional = any(_coach_evidence_quality(paragraph) == "provisional" for paragraph in quoted_paragraphs)
    if (
        provisional
        and request.coach_profile != PARTICIPATION_PROFILE
        and not _is_clarification_only_recommendation(recommendation)
        and _card_contains_material_assertion(
            title,
            recommendation,
            reason,
            request=request,
        )
    ):
        raise IntelligenceResponseValidationError(
            "provisional ASR evidence may only support a clarification, not a material coach claim",
            category="semantic_safety",
        )

def _validate_coach_claim_grounding(
    *,
    title: str,
    recommendation: str,
    reason: str,
    evidence_quote: str,
    evidence_ids: tuple[str, ...],
    request: RealtimeIntelligenceRequest,
    reason_field: str = "reason",
) -> None:
    # The paragraph ids establish provenance, but only the exact quote establishes
    # which facts the card may repeat.  Otherwise a model can cite an innocuous
    # fragment and silently borrow an owner, deadline, number, polarity, or term
    # from somewhere else in the same (potentially noisy) ASR paragraph.
    facts = _grounding_facts(request, evidence_quote)
    violations: set[str] = set()
    claim_fields: dict[str, list[str]] = {}
    for claim_field, value in (("title", title), ("recommendation", recommendation), (reason_field, reason)):
        # The host's v2 direct contract separates exact sourced facts from a
        # proposed design. Lexical state/quantity matching cannot distinguish
        # a future target from an assertion about today's implementation.
        # Keep the title, reason and cited facts strict; never promote this
        # proposal field into confirmed project facts or decisions.
        if (
            claim_field == "recommendation"
            and request.coach_profile == PARTICIPATION_PROFILE
            and request.request_metadata.get("automatic_direct") is True
            and request.request_metadata.get("proposal_contract") == "participation_proposal.v2"
        ):
            continue
        _check_claim_field(value, request, claim_field, facts, violations, claim_fields)
    if violations:
        raise IntelligenceResponseValidationError(
            "coach intervention introduces material facts absent from referenced ASR evidence: "
            + ", ".join(sorted(violations)),
            category="semantic_safety",
            claim_fields=claim_fields,
        )

    _validate_claim_scope(request, recommendation, title, reason, evidence_quote)


    _check_provisional_evidence(evidence_quote, evidence_ids, request, recommendation, title, reason)
