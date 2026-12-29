from __future__ import annotations

from typing import Any

from .grounding import _validate_coach_claim_grounding
from .request import RealtimeIntelligenceRequest
from .validation import (
    IntelligenceResponseValidationError,
    _normalize_for_evidence,
    _required_object,
    _required_response_text,
    _response_confidence,
)


def _structured_coach_text_list(
    value: Any,
    *,
    field: str,
    maximum_items: int = 3,
) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum_items:
        raise IntelligenceResponseValidationError(
            f"{field} must be an array with at most {maximum_items} items"
        )
    return [
        _required_response_text(item, f"{field}[{index}]", maximum=160)
        for index, item in enumerate(value)
    ]


def _coaching_fields(value):
    package = _required_object(value, "intervention.coaching_package")
    expected_fields = {
        "headline",
        "question_intent",
        "core_judgement",
        "why_it_matters",
        "say_this_addition",
        "missing_points",
        "constraints",
        "risks",
        "next_actions",
        "likely_follow_ups",
        "evidence_refs",
        "confidence",
    }
    unexpected = set(package) - expected_fields
    if unexpected:
        raise IntelligenceResponseValidationError(
            "intervention.coaching_package contains unsupported fields: "
            + ", ".join(sorted(unexpected))
        )
    return package


def _coaching_narrative(package, title, reason, recommendation):
    headline = _required_response_text(
        package.get("headline"),
        "intervention.coaching_package.headline",
        maximum=100,
    )
    question_intent = _required_response_text(
        package.get("question_intent"),
        "intervention.coaching_package.question_intent",
        maximum=180,
    )
    core_judgement = _required_response_text(
        package.get("core_judgement"),
        "intervention.coaching_package.core_judgement",
        maximum=220,
    )
    why_it_matters = _required_response_text(
        package.get("why_it_matters"),
        "intervention.coaching_package.why_it_matters",
        maximum=300,
    )
    say_this_addition = _required_response_text(
        package.get("say_this_addition"),
        "intervention.coaching_package.say_this_addition",
        maximum=800,
    )
    if len(say_this_addition) < 8:
        raise IntelligenceResponseValidationError(
            "intervention.coaching_package.say_this_addition is too short"
        )
    if headline != title or why_it_matters != reason or say_this_addition != recommendation:
        raise IntelligenceResponseValidationError(
            "structured coaching package aliases do not match the visible card"
        )
    return headline, question_intent, core_judgement, why_it_matters, say_this_addition


def _likely_follow_ups(package):
    likely_raw = package.get("likely_follow_ups")
    if not isinstance(likely_raw, list) or len(likely_raw) > 2:
        raise IntelligenceResponseValidationError(
            "intervention.coaching_package.likely_follow_ups must have at most two items"
        )
    likely_follow_ups: list[dict[str, str]] = []
    for index, raw_follow_up in enumerate(likely_raw):
        follow_up = _required_object(
            raw_follow_up,
            f"intervention.coaching_package.likely_follow_ups[{index}]",
        )
        if set(follow_up) - {"question", "answer_angle"}:
            raise IntelligenceResponseValidationError(
                f"intervention.coaching_package.likely_follow_ups[{index}] contains unsupported fields"
            )
        likely_follow_ups.append(
            {
                "question": _required_response_text(
                    follow_up.get("question"),
                    f"intervention.coaching_package.likely_follow_ups[{index}].question",
                    maximum=160,
                ),
                "answer_angle": _required_response_text(
                    follow_up.get("answer_angle"),
                    f"intervention.coaching_package.likely_follow_ups[{index}].answer_angle",
                    maximum=240,
                ),
            }
        )
    return likely_follow_ups


def _structured_evidence(package, request, evidence_ids):
    evidence_refs_raw = package.get("evidence_refs")
    if (
        not isinstance(evidence_refs_raw, list)
        or not evidence_refs_raw
        or len(evidence_refs_raw) > 12
    ):
        raise IntelligenceResponseValidationError(
            "intervention.coaching_package.evidence_refs must be a non-empty bounded array"
        )
    paragraphs = request.paragraphs_by_id
    evidence_refs: list[dict[str, str]] = []
    seen_ref_ids: set[str] = set()
    for index, raw_ref in enumerate(evidence_refs_raw):
        ref = _required_object(
            raw_ref,
            f"intervention.coaching_package.evidence_refs[{index}]",
        )
        if set(ref) - {"segment_id", "quote"}:
            raise IntelligenceResponseValidationError(
                f"intervention.coaching_package.evidence_refs[{index}] contains unsupported fields"
            )
        segment_id = _required_response_text(
            ref.get("segment_id"),
            f"intervention.coaching_package.evidence_refs[{index}].segment_id",
            maximum=200,
        )
        quote = _required_response_text(
            ref.get("quote"),
            f"intervention.coaching_package.evidence_refs[{index}].quote",
            maximum=1_000,
        )
        paragraph = paragraphs.get(segment_id)
        if (
            segment_id not in evidence_ids
            or segment_id in seen_ref_ids
            or paragraph is None
            or _normalize_for_evidence(quote) not in _normalize_for_evidence(paragraph.text)
        ):
            raise IntelligenceResponseValidationError(
                "intervention.coaching_package.evidence_refs must quote referenced evidence verbatim",
                category="evidence",
            )
        seen_ref_ids.add(segment_id)
        evidence_refs.append({"segment_id": segment_id, "quote": quote})
    return evidence_refs


def _validated_coaching_confidence(package, confidence):
    package_confidence = _response_confidence(
        package.get("confidence"),
        "intervention.coaching_package.confidence",
    )
    if abs(package_confidence - confidence) > 1e-9:
        raise IntelligenceResponseValidationError(
            "intervention.coaching_package.confidence must match intervention.confidence"
        )
    return package_confidence


def _validate_structured_claims(
    question_intent, core_judgement, parsed, likely_follow_ups, headline, why_it_matters,
    evidence_quote, evidence_ids, request,
):
    structured_grounding_text = "\n".join(
        (
            question_intent,
            core_judgement,
            *parsed["missing_points"],
            *parsed["constraints"],
            *parsed["risks"],
            *parsed["next_actions"],
            *(item["question"] for item in likely_follow_ups),
            *(item["answer_angle"] for item in likely_follow_ups),
        )
    )
    _validate_coach_claim_grounding(
        title=headline,
        recommendation=structured_grounding_text,
        reason=why_it_matters,
        evidence_quote=evidence_quote,
        evidence_ids=evidence_ids,
        request=request,
    )

def _parse_structured_coaching_package(
    value: Any,
    *,
    request: RealtimeIntelligenceRequest,
    title: str,
    recommendation: str,
    reason: str,
    evidence_ids: tuple[str, ...],
    evidence_quote: str,
    confidence: float,
) -> dict[str, Any] | None:
    if value is None:
        return None
    package = _coaching_fields(value)

    headline, question_intent, core_judgement, why_it_matters, say_this_addition = _coaching_narrative(
        package, title, reason, recommendation,
    )

    likely_follow_ups = _likely_follow_ups(package)

    evidence_refs = _structured_evidence(package, request, evidence_ids)

    package_confidence = _validated_coaching_confidence(package, confidence)

    parsed = {
        "headline": headline,
        "question_intent": question_intent,
        "core_judgement": core_judgement,
        "why_it_matters": why_it_matters,
        "say_this_addition": say_this_addition,
        "missing_points": _structured_coach_text_list(
            package.get("missing_points"),
            field="intervention.coaching_package.missing_points",
        ),
        "constraints": _structured_coach_text_list(
            package.get("constraints"),
            field="intervention.coaching_package.constraints",
        ),
        "risks": _structured_coach_text_list(
            package.get("risks"),
            field="intervention.coaching_package.risks",
        ),
        "next_actions": _structured_coach_text_list(
            package.get("next_actions"),
            field="intervention.coaching_package.next_actions",
        ),
        "likely_follow_ups": likely_follow_ups,
        "evidence_refs": evidence_refs,
        "confidence": package_confidence,
    }
    _validate_structured_claims(
        question_intent, core_judgement, parsed, likely_follow_ups, headline, why_it_matters,
        evidence_quote, evidence_ids, request,
    )
    return parsed
