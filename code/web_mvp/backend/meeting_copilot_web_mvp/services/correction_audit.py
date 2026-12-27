from __future__ import annotations

import re
from copy import deepcopy
from typing import Any, Mapping, Sequence

from fastapi import HTTPException

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.v2_persistence import transcript_evidence_hash

from .app_constants import (
    _REALTIME_CORRECTION_ASR_BLOCKERS,
    CORRECTION_BLOCKED_BY_ASR_QUALITY,
    DEGRADED_ASR_SESSION,
    REALTIME_CORRECTION_LANE_RETRY_MS,
    REALTIME_CORRECTION_PRIORITY_RETRY_MS,
)


class V2TranscriptRevisionConflict(RuntimeError):
    retryable = False


class AutomaticCoachCorrectionDeferred(RuntimeError):
    """Wait for canonical L2 without consuming an automatic model attempt."""

    preserve_attempt = True
    retry_after_ms = 1_000

    def __init__(self) -> None:
        super().__init__("automatic coach is waiting for this meeting's transcript correction")


class CorrectionBatchDeferred(RuntimeError):
    def __init__(self, retry_after_ms: int) -> None:
        super().__init__("transcript correction batch is waiting for its realtime interval")
        self.retry_after_ms = max(250, int(retry_after_ms))


class CorrectionLaneCapacityDeferred(RuntimeError):
    """Keep correction durable work queued while its own lane is saturated."""

    preserve_attempt = True
    retry_after_ms = REALTIME_CORRECTION_LANE_RETRY_MS

    def __init__(self) -> None:
        super().__init__("transcript correction Provider lane is at capacity")


class CorrectionProviderPriorityDeferred(RuntimeError):
    """Yield a live correction job while the same meeting has Pi work open."""

    preserve_attempt = True
    retry_after_ms = REALTIME_CORRECTION_PRIORITY_RETRY_MS

    def __init__(self, *, blocking_job_ids: list[str] | tuple[str, ...]) -> None:
        self.blocking_job_ids = tuple(str(job_id) for job_id in blocking_job_ids)
        super().__init__("realtime intelligence has Provider priority for this live meeting")


def _realtime_correction_provider_error_code(error: BaseException) -> str:
    """Classify correction transport failures without persisting provider text."""

    category = str(getattr(error, "category", "") or "").strip().lower()
    if category == "timeout":
        return "provider_timeout"
    if category == "transport":
        return "provider_transport"
    if int(getattr(error, "status_code", 0) or 0) == 502:
        return "provider_502"
    return "realtime_correction_provider_failed"


def _correction_original_evidence_hashes(events: list[dict[str, Any]]) -> dict[str, str]:
    """Hash immutable finals; conflicting duplicate identities fail closed."""
    hashes: dict[str, set[str]] = {}
    for event in events:
        if event.get("event_type") not in {"final", "transcript_final"}:
            continue
        payload = event.get("payload") or {}
        segment_id = str(payload.get("segment_id") or event.get("segment_id") or "")
        text = str(payload.get("normalized_text") or payload.get("text")
                   or event.get("normalized_text") or event.get("text") or "").strip()
        if segment_id and text:
            hashes.setdefault(segment_id, set()).add(transcript_evidence_hash(segment_id, text))
    return {segment_id: next(iter(values)) for segment_id, values in hashes.items() if len(values) == 1}


def _safe_returned_correction_usage(value: Any) -> tuple[dict[str, int], bool]:
    """Keep only reliable token counters; response content is never an audit."""
    if not isinstance(value, Mapping):
        return {}, False
    counters = {
        key: value[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        if type(value.get(key)) is int and 0 <= value[key] <= (2**63 - 1)
    }
    if "prompt_tokens" in counters and "completion_tokens" in counters:
        total = counters["prompt_tokens"] + counters["completion_tokens"]
        if total <= (2**63 - 1):
            counters["total_tokens"] = max(total, counters.get("total_tokens", 0))
    # Even a partial positive counter is known consumption. Keep its exact
    # fields so missing counters do not become a false zero-cost assertion.
    known = any(count > 0 for count in counters.values())
    return counters, known


def _audited_terminal_correction_batch(record: dict[str, Any], anchor: str) -> dict[str, Any] | None:
    """Recover a failed old anchor only from exact provider batch evidence."""
    status = dict(record.get("realtime_transcript_correction") or {})
    terminal = set(status.get("terminal_failed_segment_ids") or [])
    if anchor not in terminal:
        return None
    original_hashes = _correction_original_evidence_hashes(list(record.get("events") or []))
    local_errors = {"correction_usage_record_failed", "correction_terminology_changed_after_response", "correction_post_response_failed"}
    allowed_errors = {"provider_timeout", "provider_transport", "provider_502", "realtime_correction_provider_failed", *local_errors}
    audits = [audit for audit in status.get("batch_audits") or []
              if isinstance(audit, dict) and audit.get("status") in {"provider_failed", "local_post_response_failed"}
              and audit.get("error_code") in allowed_errors
              and audit.get("purpose", "realtime_transcript_correction") == "realtime_transcript_correction"
              and audit.get("provider_lane", "correction") == "correction"]
    exposures: dict[str, int] = {}
    for audit in audits:
        if audit.get("status") != "provider_failed":
            continue
        for segment_id in set(audit.get("segment_ids") or []):
            exposures[segment_id] = exposures.get(segment_id, 0) + 1
    for audit in reversed(audits):
        if anchor not in audit.get("segment_ids", []):
            continue
        batch_id = str(audit.get("batch_id") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", batch_id):
            continue
        frozen = audit.get("target_evidence_hashes")
        exact_terminal = audit.get("terminal_segment_ids")
        local = audit.get("status") == "local_post_response_failed"
        if local and (audit.get("error_code") not in local_errors
                      or audit.get("failure_stage") != "local_post_response"
                      or audit.get("provider_outcome") != "success"
                      or frozen is None):
            return None
        expected: dict[str, str] = {}
        for segment_id in set(audit.get("segment_ids") or []).intersection(terminal):
            original_hash = original_hashes.get(segment_id)
            if original_hash is None:
                continue
            if frozen is not None:
                if not isinstance(frozen, dict) or frozen.get(segment_id) != original_hash:
                    continue
                if not isinstance(exact_terminal, list) or segment_id not in exact_terminal:
                    continue
            elif audit["error_code"] in {"provider_timeout", "provider_transport", "provider_502"} and exposures.get(segment_id, 0) < 2:
                continue
            expected[segment_id] = original_hash
        if anchor in expected:
            return {"batch_id": batch_id, "error_class": str(audit["error_code"]),
                    "expected_evidence_hashes": expected,
                    "completed_at_ms": max(0, int(audit.get("completed_at_ms") or 0))}
        # Never fall back to an older audit when the latest frozen evidence
        # explicitly disagrees or does not attest a terminal outcome.
        return None
    return None


class RealtimeCorrectionProviderError(HTTPException):
    def __init__(
        self,
        *,
        retryable: bool,
        durable_error_class: str = "realtime_correction_provider_failed",
        failed_batch: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            status_code=502,
            detail=llm_service.provider_error_payload(
                error_code="realtime_correction_provider_failed",
                message="Realtime correction provider request failed",
            ),
        )
        self.retryable = bool(retryable)
        self.durable_error_class = str(durable_error_class or "realtime_correction_provider_failed")
        self.failed_batch = deepcopy(failed_batch) if failed_batch is not None else None


class RealtimeCorrectionPostResponseError(HTTPException):
    """A completed paid response could not be committed locally; never resend it."""

    def __init__(self, *, durable_error_class: str, failed_batch: dict[str, Any]) -> None:
        super().__init__(
            status_code=409,
            detail={
                "error_code": "realtime_correction_local_post_response_failed",
                "message": "Correction response could not be safely committed locally",
            },
        )
        self.retryable = False
        self.durable_error_class = durable_error_class
        self.failed_batch = deepcopy(failed_batch)


def _correction_blocker_error_code_for_blockers(
    blockers: Sequence[object] | None,
) -> str | None:
    """Map ASR eligibility blockers to a safe, non-retryable durable code."""

    normalized = {
        str(blocker or "").strip()
        for blocker in (blockers or ())
        if str(blocker or "").strip()
    }
    if "asr_semantic_quality_blocked" in normalized:
        return CORRECTION_BLOCKED_BY_ASR_QUALITY
    if "degraded_asr_session" in normalized:
        return DEGRADED_ASR_SESSION
    if normalized.intersection(_REALTIME_CORRECTION_ASR_BLOCKERS):
        return CORRECTION_BLOCKED_BY_ASR_QUALITY
    return None


def _realtime_correction_blocker_error_code(error: BaseException) -> str | None:
    """Extract a blocker code from a realtime correction eligibility error.

    The public route continues to expose the original HTTP 409 detail. Durable
    execution only persists this bounded code and never persists provider or
    session text. The fallback parser keeps compatibility with older callers
    that construct a plain ``HTTPException`` instead of attaching ``blockers``.
    """

    explicit = str(getattr(error, "durable_error_class", "") or "").strip()
    if explicit in {CORRECTION_BLOCKED_BY_ASR_QUALITY, DEGRADED_ASR_SESSION}:
        return explicit
    if not isinstance(error, HTTPException) or int(error.status_code or 0) != 409:
        return None

    blockers = getattr(error, "blockers", None)
    if not isinstance(blockers, (list, tuple, set, frozenset)):
        detail = error.detail
        if isinstance(detail, Mapping):
            blockers = detail.get("blockers")
        elif isinstance(detail, str) and "blockers:" in detail:
            blockers = detail.split("blockers:", 1)[1].split(",")
    if not isinstance(blockers, (list, tuple, set, frozenset)):
        return None
    return _correction_blocker_error_code_for_blockers(blockers)


class CorrectionProviderTerminalDegraded(RuntimeError):
    """Stop a durable correction job once a local budget gate has closed."""

    retryable = False

    def __init__(self, error_code: str) -> None:
        super().__init__(error_code)
        self.durable_error_class = error_code


class CorrectionResultRejected(RuntimeError):
    """Keep a rejected correction distinct from a successful unchanged result."""

    def __init__(self, error_code: str, *, retryable: bool) -> None:
        super().__init__(error_code)
        self.durable_error_class = error_code
        self.retryable = bool(retryable)


class ProviderRuntimeNotConfiguredDeferred(RuntimeError):
    preserve_attempt = True
    retry_after_ms = 10_000
    pause_until_explicit_resume = True

    def __init__(self) -> None:
        super().__init__("AI provider is waiting for explicit desktop connection")
