from __future__ import annotations

import re
from typing import Any, Mapping

from meeting_copilot_web_mvp.participation_contract import PARTICIPATION_PROFILE

from .claim_scope import _card_contains_material_assertion, _glossary_claim_terms
from .claims import (
    _claim_tokens,
    _normalize_claim_token,
    _number_claim_tokens,
    _owner_assignment_values,
    _state_polarities,
)
from .grounding import _validate_coach_claim_grounding
from .parsing import _parse_evidence_ids, _validate_evidence_quote
from .request import RealtimeIntelligenceRequest
from .rules import _COACH_QUANTITY_REFERENCE_RE, _COACH_TIME_RE
from .validation import (
    IntelligenceResponseValidationError,
    _required_response_text,
    _response_alias_text,
)


def _normalized_quantity_card(value, normalized_recommendation, package, matches):
    normalized_card = dict(value)
    for key in ("recommendation", "say_this", "sayThis"):
        if key == "recommendation" or key in normalized_card:
            normalized_card[key] = normalized_recommendation
    if isinstance(package, Mapping):
        normalized_card["coaching_package"] = {**package, "say_this_addition": normalized_recommendation}
    return normalized_card, {"mode": "remove_anaphoric_count", "removed_references": len(matches)}

def _normalize_pi_quantity_reference(
    value: Any, *, request: RealtimeIntelligenceRequest,
) -> tuple[Any, dict[str, Any]]:
    """Drop only an anaphoric count following a source-grounded explicit list.

    No new business quantity is accepted. The host removes the pronoun/count
    instead of treating a derived cardinality as a fact, and strictly rechecks
    the unchanged listed conditions and remainder of the recommendation.
    """
    if (request.request_metadata.get("automatic_direct") is True
        and request.request_metadata.get("proposal_contract") == "participation_proposal.v2"):
        return value, {}
    if not isinstance(value, Mapping):
        return value, {}
    try:
        title = _required_response_text(value.get("title"), "intervention.title", maximum=80)
        recommendation = _response_alias_text(value, primary_key="recommendation", alias_keys=("say_this", "sayThis"),
            field="intervention.recommendation", alias_field="intervention.say_this", maximum=800)
        matches = list(_COACH_QUANTITY_REFERENCE_RE.finditer(recommendation))
        if not matches or len(matches) > 6:
            return value, {}
        if any(match.group("count") not in {"1", "2", "3", "4", "5", "6", "一", "二", "两", "三", "四", "五", "六"} for match in matches):
            return value, {}
        evidence_ids = _parse_evidence_ids(value.get("evidence_segment_ids"), request=request, field="intervention")
        evidence_quote = _required_response_text(value.get("evidence_quote"), "intervention.evidence_quote", maximum=1_000)
        _validate_evidence_quote(evidence_quote, evidence_ids=evidence_ids, request=request, field="intervention.evidence_quote")
        package = value.get("coaching_package")
        if isinstance(package, Mapping) and _required_response_text(
            package.get("say_this_addition"), "intervention.coaching_package.say_this_addition", maximum=800
        ) != recommendation:
            return value, {}
        grounding = _normalize_claim_token("\n".join((evidence_quote,
            *(str(item.get("quote") or "") for item in request.document_evidence))))
        for match in matches:
            # Stay inside the bounded recommendation; do not borrow an unseen
            # list from another card, a prior AI answer, or the whole document.
            clauses = [part.strip() for part in re.split(r"[；;。！？!?\n]", recommendation[:match.start()]) if part.strip()]
            if not clauses:
                return value, {}
            parts = [part.strip() for part in re.split(r"、|以及|和|与|及", clauses[-1]) if part.strip()]
            if not 2 <= len(parts) <= 6 or len(set(parts)) != len(parts):
                return value, {}
            for part in parts:
                normalized = _normalize_claim_token(part)
                has_literal_source_anchor = any(normalized[index:index + 4] in grounding for index in range(max(0, len(normalized) - 3)))
                if not has_literal_source_anchor and not _card_contains_material_assertion(part, request=request):
                    return value, {}
                _validate_coach_claim_grounding(title="", recommendation=f"请确认{part}", reason="",
                    evidence_quote=evidence_quote, evidence_ids=evidence_ids, request=request)
        normalized_recommendation = _COACH_QUANTITY_REFERENCE_RE.sub("", recommendation)
        if len(normalized_recommendation.strip()) < 8:
            return value, {}
        _validate_coach_claim_grounding(title=title, recommendation=normalized_recommendation, reason="",
            evidence_quote=evidence_quote, evidence_ids=evidence_ids, request=request)
    except IntelligenceResponseValidationError:
        return value, {}
    return _normalized_quantity_card(value, normalized_recommendation, package, matches)


def _replacement_reason(retained, request, evidence_quote, title, recommendation, evidence_ids):
    source_type = None
    if retained:
        grounded_reason = "\n".join(retained)
        mode = "filtered"
    else:
        mode = "source_quote_fallback"
        grounded_reason = ""
        candidates = [("document", str(item.get("quote") or "")) for item in request.document_evidence]
        candidates.append(("transcript", evidence_quote))
        prefix = "原文依据：\n" if request.coach_profile == PARTICIPATION_PROFILE else "原文依据："
        for kind, quote in candidates:
            quote = quote.strip()
            if request.coach_profile == PARTICIPATION_PROFILE and len(quote) > 300 - len(prefix):
                # Keep a verbatim complete clause: a cut state predicate could
                # falsely change the subject/object checked by strict grounding.
                bounded = quote[:300 - len(prefix)]
                boundary = max((match.end() for match in re.finditer(r"[。！？!?；;\n]", bounded)), default=0)
                quote = bounded[:boundary].strip()
            else:
                quote = quote[:294].strip()
            if not quote:
                continue
            replacement = f"{prefix}{quote}"
            try:
                _validate_coach_claim_grounding(title=title, recommendation=recommendation, reason=replacement,
                    evidence_quote=evidence_quote, evidence_ids=evidence_ids, request=request)
            except IntelligenceResponseValidationError:
                continue
            grounded_reason, source_type = replacement, kind
            break
        if not grounded_reason:
            # reason is a required field in the existing card contract.
            raise IntelligenceResponseValidationError("coach explanation has no grounded line or valid source quote", category="semantic_safety")
    return source_type, grounded_reason, mode

def _ground_pi_intervention_reason(
    value: Any, *, request: RealtimeIntelligenceRequest,
) -> tuple[Any, dict[str, Any]]:
    """Validate the recommendation first, then retain only grounded explanation.

    This host-only repair never invents a recommendation, a fact or confidence.
    The strict parser still checks the whole final card and current source
    bindings. Raw model explanation is deliberately absent from diagnostics.
    """
    if not isinstance(value, Mapping):
        return value, {}
    try:
        evidence_ids = _parse_evidence_ids(value.get("evidence_segment_ids"), request=request, field="intervention")
        evidence_quote = _required_response_text(value.get("evidence_quote"), "intervention.evidence_quote", maximum=1_000)
        _validate_evidence_quote(evidence_quote, evidence_ids=evidence_ids, request=request, field="intervention.evidence_quote")
        title = _required_response_text(value.get("title"), "intervention.title", maximum=80)
        current_answer = request.rolling_state.get("current_answer")
        deep = request.trigger_type in {"user_request", "task_due", "answer_ready"} and isinstance(current_answer, Mapping) and bool(str(current_answer.get("answer") or "").strip())
        recommendation = _response_alias_text(value, primary_key="recommendation", alias_keys=("say_this", "sayThis"),
            field="intervention.recommendation", alias_field="intervention.say_this", maximum=800 if deep else 300 if request.coach_profile == PARTICIPATION_PROFILE else 120)
        reason = _response_alias_text(value, primary_key="reason", alias_keys=("why_now", "whyNow"),
            field="intervention.reason", alias_field="intervention.why_now", maximum=300)
        package = value.get("coaching_package")
        if isinstance(package, Mapping) and _required_response_text(
            package.get("why_it_matters"), "intervention.coaching_package.why_it_matters", maximum=300
        ) != reason:
            # Explanation repair cannot silently reconcile conflicting aliases.
            return value, {}
        if len(recommendation) < 8:
            return value, {}
        # A bad explanation must never rescue an unsupported recommendation.
        _validate_coach_claim_grounding(title=title, recommendation=recommendation, reason="",
            evidence_quote=evidence_quote, evidence_ids=evidence_ids, request=request)
    except IntelligenceResponseValidationError:
        return value, {}

    lines = [line.strip() for line in reason.splitlines() if line.strip()]
    retained: list[str] = []
    for line in lines:
        try:
            _validate_coach_claim_grounding(title=title, recommendation=recommendation, reason=line,
                evidence_quote=evidence_quote, evidence_ids=evidence_ids, request=request)
        except IntelligenceResponseValidationError:
            continue
        retained.append(line)
    if len(retained) == len(lines):
        return value, {}

    source_type, grounded_reason, mode = _replacement_reason(
        retained, request, evidence_quote, title, recommendation, evidence_ids,
    )
    grounded = dict(value)
    for key in ("reason", "why_now", "whyNow"):
        if key == "reason" or key in grounded:
            grounded[key] = grounded_reason
    if isinstance(value.get("coaching_package"), Mapping):
        grounded["coaching_package"] = {**value["coaching_package"], "why_it_matters": grounded_reason}
    return grounded, {"mode": mode, "removed_lines": len(lines) - len(retained), "retained_lines": len(retained), "source_type": source_type}


def _coach_claim_violations_against_grounding(
    value: str,
    *,
    grounding_text: str,
    request: RealtimeIntelligenceRequest,
) -> set[str]:
    violations: set[str] = set()
    if _number_claim_tokens(value) - _number_claim_tokens(grounding_text):
        violations.add("number")
    if _claim_tokens(_COACH_TIME_RE, value) - _claim_tokens(_COACH_TIME_RE, grounding_text):
        violations.add("deadline")
    if _owner_assignment_values(value) - _owner_assignment_values(grounding_text):
        violations.add("owner")
    if _state_polarities(value) - _state_polarities(grounding_text):
        violations.add("state")
    if _glossary_claim_terms(value, request=request) - _glossary_claim_terms(
        grounding_text,
        request=request,
    ):
        violations.add("product_name")
    return violations


def _ground_recommendation(value, grounding_text, request, grounded, package, changed_fields):
    recommendation_values = tuple(
        text.strip()
        for key in ("recommendation", "say_this", "sayThis")
        if isinstance((text := value.get(key)), str) and text.strip()
    )
    if recommendation_values and len(set(recommendation_values)) == 1:
        recommendation = recommendation_values[0]
        grounded_lines: list[str] = []
        recommendation_changed = False
        for line in recommendation.splitlines():
            normalized = line.strip()
            if not normalized:
                continue
            violations = _coach_claim_violations_against_grounding(
                normalized,
                grounding_text=grounding_text,
                request=request,
            )
            if not violations:
                grounded_lines.append(normalized)
                continue
            recommendation_changed = True
        if recommendation_changed:
            if not grounded_lines:
                return value, ()
            grounded_recommendation = "\n".join(grounded_lines)
            grounded["recommendation"] = grounded_recommendation
            for alias in ("say_this", "sayThis"):
                if alias in value:
                    grounded[alias] = grounded_recommendation
            if package is not None:
                package["say_this_addition"] = grounded_recommendation
            changed_fields.append("recommendation")


def _ground_pi_deep_intervention(
    value: Any,
    *,
    request: RealtimeIntelligenceRequest,
    validation_error: IntelligenceResponseValidationError,
) -> tuple[Mapping[str, Any] | Any, tuple[str, ...]]:
    """Remove unsupported clauses while preserving useful grounded content.

    The strict parser remains authoritative. This narrow repair is limited to
    Pi's second-pass Answer supplement and never repairs structural or evidence
    failures. It mirrors the Fast Answer commit barrier: useful grounded text is
    retained. No generic card is invented when all recommendations are unsafe.
    """

    if (
        validation_error.category != "semantic_safety"
        or "introduces material facts" not in str(validation_error)
        or not isinstance(value, Mapping)
        or request.trigger_type not in {"answer_ready", "user_request", "task_due"}
    ):
        return value, ()
    current_answer = (
        request.rolling_state.get("current_answer")
        if isinstance(request.rolling_state, Mapping)
        else None
    )
    answer_text = (
        str(current_answer.get("answer") or "").strip()
        if isinstance(current_answer, Mapping)
        else ""
    )
    evidence_quote = value.get("evidence_quote")
    if not answer_text or not isinstance(evidence_quote, str) or not evidence_quote.strip():
        return value, ()
    grounding_text = evidence_quote.strip()
    grounded = dict(value)
    package = (
        dict(value["coaching_package"])
        if isinstance(value.get("coaching_package"), Mapping)
        else None
    )
    changed_fields: list[str] = []

    title = value.get("title")
    if isinstance(title, str) and _coach_claim_violations_against_grounding(
        title,
        grounding_text=grounding_text,
        request=request,
    ):
        grounded["title"] = "补齐判断边界"
        if package is not None:
            package["headline"] = grounded["title"]
        changed_fields.append("title")

    _ground_recommendation(value, grounding_text, request, grounded, package, changed_fields)

    if package is not None and changed_fields:
        grounded["coaching_package"] = package
    return grounded, tuple(changed_fields)
