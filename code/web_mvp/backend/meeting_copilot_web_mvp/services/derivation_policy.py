from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import asr_refiner, llm_service, realtime_transcript_correction
from meeting_copilot_web_mvp.asr_semantic_quality import (
    BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER,
)
from meeting_copilot_web_mvp.asr_semantic_quality import (
    evaluate_semantic_quality,
)

from .app_constants import _NON_BLOCKING_ASR_RESOURCE_POLICY_REASONS, _RECOVERABLE_TRANSCRIPT_DEGRADATION_REASONS
from .live_history import _dedupe_strings, _enabled_llm_execution_blockers


def _has_causally_closed_unrefined_online_final(record: dict[str, Any]) -> bool:
    """Trust only the native ACK/PCM-gated online terminal, not warm drafts.

    The stream producer assigns this final source only after its closed VAD,
    resident ACK and actual voice PCM checks. Keep transport/dependency tails
    blocked even when an earlier endpoint was legitimately warming.
    """
    safe_reasons = {
        asr_refiner.WARMING_REFINEMENT_REASON,
        *asr_refiner.ONLINE_FINAL_RESOURCE_GUARD_ERRORS,
    }
    found = False
    for event in record.get("events") or []:
        payload = event.get("payload") or event
        status = str(payload.get("refinement_status") or "")
        reason = str(payload.get("refinement_reason") or "")
        if status in {"failed", "unavailable"} and reason not in safe_reasons:
            return False
        is_closed_online_final = (
            event.get("event_type") in {"final", "transcript_final"}
            and payload.get("final_source") == "local_realtime_online_final"
            and payload.get("is_final") is True
            and payload.get("authoritative") is True
            and str(payload.get("text") or "").strip()
            and int(payload.get("end_ms") or 0) > int(payload.get("start_ms") or 0)
            and (
                status == "unavailable"
                and reason == asr_refiner.WARMING_REFINEMENT_REASON
                or status == "failed"
                and reason in asr_refiner.ONLINE_FINAL_RESOURCE_GUARD_ERRORS
            )
        )
        if (
            event.get("event_type") in {"final", "transcript_final"}
            and status in {"failed", "unavailable"}
            and reason in safe_reasons
            and not is_closed_online_final
        ):
            return False
        if is_closed_online_final:
            found = True
    return found


def _realtime_correction_blockers(record: dict[str, Any]) -> list[str]:
    """Allow correction of persisted finals across recoverable quality tails."""
    blockers = _enabled_llm_execution_blockers(record)
    degradation_reasons = {str(reason) for reason in record.get("degradation_reasons") or []}
    persisted_final_available = any(
        event.get("event_type") in {"final", "transcript_final"}
        and str((event.get("payload") or {}).get("text") or event.get("text") or "").strip()
        for event in record.get("events") or []
    )
    allowed: set[str] = set()
    if _has_recoverable_semantic_quality_failure(record):
        allowed.update({ASR_SEMANTIC_QUALITY_BLOCKER, "degraded_asr_session"})
    recoverable_reasons = _RECOVERABLE_TRANSCRIPT_DEGRADATION_REASONS | _NON_BLOCKING_ASR_RESOURCE_POLICY_REASONS
    closed_online_policy_reasons = {
        asr_refiner.RESOURCE_GUARD_ONLINE_FINAL_REASON,
        asr_refiner.WARMING_ONLINE_FINAL_REASON,
        asr_refiner.BACKGROUND_REFINEMENT_WARMING_REASON,
    }
    recoverable_reasons = recoverable_reasons - closed_online_policy_reasons
    if _has_causally_closed_unrefined_online_final(record):
        recoverable_reasons = recoverable_reasons | closed_online_policy_reasons
    if persisted_final_available and degradation_reasons and degradation_reasons <= recoverable_reasons:
        allowed.add("degraded_asr_session")
    return [blocker for blocker in blockers if blocker not in allowed]


def _has_recoverable_semantic_quality_failure(record: dict[str, Any]) -> bool:
    quality = dict(record.get("asr_semantic_quality") or {})
    reasons = set(str(reason) for reason in list(record.get("degradation_reasons") or []))
    return (
        quality.get("status") == "blocked"
        and quality.get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER
        and reasons <= {ASR_SEMANTIC_QUALITY_BLOCKER}
    )


def _recompute_asr_semantic_quality(record: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the effective transcript projection, including accepted revisions."""
    texts: list[str] = []
    for event in realtime_transcript_correction.effective_final_events(record):
        payload = event.get("payload") or {}
        text = str(
            payload.get("normalized_text")
            or payload.get("text")
            or event.get("normalized_text")
            or event.get("text")
            or ""
        ).strip()
        if text:
            texts.append(text)
    if not texts:
        return record
    quality = evaluate_semantic_quality(" ".join(texts))
    raw_reasons = list(record.get("degradation_reasons") or [])
    non_quality_reasons = [
        reason for reason in raw_reasons if reason not in {ASR_SEMANTIC_QUALITY_BLOCKER, "degraded_asr_session"}
    ]
    reasons = list(non_quality_reasons)
    if "degraded_asr_session" in raw_reasons and non_quality_reasons:
        reasons.insert(0, "degraded_asr_session")
    if quality.get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER:
        reasons.append(ASR_SEMANTIC_QUALITY_BLOCKER)
    return {
        **record,
        "asr_semantic_quality": quality,
        "degradation_reasons": _dedupe_strings(reasons),
    }


def _ensure_enabled_llm_allowed(
    record: dict[str, Any],
    *,
    allow_non_acceptance_execution: bool,
) -> None:
    if allow_non_acceptance_execution:
        return
    blockers = _enabled_llm_execution_blockers(record)
    degradation_reasons = {str(reason) for reason in record.get("degradation_reasons") or []}
    persisted_final_available = any(
        event.get("event_type") in {"final", "transcript_final"}
        and str((event.get("payload") or {}).get("text") or event.get("text") or "").strip()
        for event in record.get("events") or []
    )
    # ``online_only`` is an explicit resource policy, not a transcript safety
    # failure.  A real final remains eligible when that policy is combined
    # with a recoverable boundary/refinement tail (for example the resident
    # FunASR ACK arriving after the browser boundary timeout).
    recoverable_degradation_reasons = (
        _RECOVERABLE_TRANSCRIPT_DEGRADATION_REASONS | _NON_BLOCKING_ASR_RESOURCE_POLICY_REASONS
    )
    if persisted_final_available and degradation_reasons and degradation_reasons <= recoverable_degradation_reasons:
        blockers = [blocker for blocker in blockers if blocker != "degraded_asr_session"]
    if blockers:
        session_id = str(record.get("session_id") or "")
        raise HTTPException(
            status_code=409,
            detail=(
                f"ASR live session {session_id} is not eligible for enabled LLM execution; "
                f"blockers: {', '.join(blockers)}"
            ),
        )


def _ensure_llm_provider_allowed_for_derivation(
    config: llm_service.LlmConfig,
    *,
    allow_non_acceptance_execution: bool,
) -> None:
    if allow_non_acceptance_execution:
        return
    if config.is_mock:
        raise HTTPException(
            status_code=409,
            detail="mock LLM provider cannot create production derivations",
        )
