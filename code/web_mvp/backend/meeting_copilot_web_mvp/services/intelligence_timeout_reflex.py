from __future__ import annotations

import time
from typing import Any, Mapping

from meeting_copilot_web_mvp.realtime_intelligence import (
    CoachIntervention,
    build_local_reflex_intervention,
    build_realtime_coach_provenance_decision,
)

from .intelligence_job_state import IntelligenceJobRun


class IntelligenceTimeoutReflexMixin:
    def _ij_annotate_timeout_reflex(
        self,
        run: IntelligenceJobRun,
        merged,
        reflex,
        intervention,
        timeout_result,
        result_status,
        allow_without_provider_attempt,
        provider_late_result_discarded,
    ) -> None:
        merged.update(
            {
                "origin": "local_reflex",
                "runtime_requested": "pi",
                "runtime_used": "local_reflex",
                "local_reflex_kind": str(reflex.get("local_reflex_kind") or "missing_next_step"),
                "status": "intervention",
                "status_reason": (
                    "realtime_provider_circuit_local_reflex"
                    if allow_without_provider_attempt
                    else "response_validation_local_reflex"
                    if result_status == "failed"
                    else "provider_timeout_local_reflex"
                ),
                "decision_reason": intervention.reason,
                "intervention": intervention,
                "fallback_error_code": str(timeout_result.get("fallback_error_code") or "provider_timeout"),
                "fallback_reason": str(
                    "response_validation"
                    if result_status == "failed"
                    else timeout_result.get("fallback_reason")
                    if allow_without_provider_attempt
                    else "provider_timeout"
                ),
                "delivery_status": "on_time_fallback",
                # Preserve whether the deadline guard actually discarded a
                # late result. A Provider-side timeout may fail without ever
                # producing a result, even when a local hint is delivered.
                "late_result_discarded": provider_late_result_discarded,
                "agent_metrics": {
                    **(
                        dict(timeout_result.get("agent_metrics"))
                        if isinstance(timeout_result.get("agent_metrics"), Mapping)
                        else {}
                    ),
                    "fallback_runtime": "local_reflex",
                    "fallback_after_provider_failure": not allow_without_provider_attempt,
                    "fallback_after_circuit_suppression": allow_without_provider_attempt,
                    "fallback_after_response_validation": result_status == "failed",
                    "pi_intervention": False,
                    "provider_late_result_discarded": provider_late_result_discarded,
                },
            }
        )

    def _ij_merge_timeout_reflex(
        self,
        run: IntelligenceJobRun,
        reflex,
        intervention,
        timeout_result,
        result_status,
        allow_without_provider_attempt,
    ) -> dict[str, Any]:
        provider_late_result_discarded = bool(timeout_result.get("late_result_discarded"))
        merged = dict(timeout_result)
        self._ij_annotate_timeout_reflex(
            run,
            merged,
            reflex,
            intervention,
            timeout_result,
            result_status,
            allow_without_provider_attempt,
            provider_late_result_discarded,
        )
        # The fallback card is a new local decision, not the failed Pi
        # decision reused with a different origin and status. Always give
        # it its own evidence-bound identity while retaining Provider
        # failure, timing and usage diagnostics in the merged result.
        merged.update(
            build_realtime_coach_provenance_decision(
                request=run.evidence.request,
                origin="local_reflex",
                status="intervention",
                status_reason=merged["status_reason"],
                decision_reason=intervention.reason,
                intervention=intervention,
            )
        )
        return merged

    def _ij_select_timeout_reflex(
        self,
        run: IntelligenceJobRun,
        timeout_result,
        result_status,
        allow_without_provider_attempt,
    ) -> dict[str, Any]:
        fallback_candidates = [
            candidate
            for candidate in run.candidates.eligible_coach_candidate_payloads
            if str(candidate.get("event_type") or "") in {"missing_next_step", "question_pending"}
        ]
        if not fallback_candidates:
            return dict(timeout_result)
        reflex = build_local_reflex_intervention(
            run.evidence.request,
            fallback_candidates,
            now_ms=time.time_ns() // 1_000_000,
            allow_pending_question=True,
        )
        if not isinstance(reflex, Mapping) or reflex.get("intervention") is None:
            return dict(timeout_result)
        intervention = reflex["intervention"]
        if not isinstance(intervention, CoachIntervention):
            return dict(timeout_result)
        return self._ij_merge_timeout_reflex(
            run, reflex, intervention, timeout_result, result_status, allow_without_provider_attempt
        )

    def _ij_maybe_build_timeout_local_reflex(
        self, run: IntelligenceJobRun,
        timeout_result: Mapping[str, Any],
        *,
        allow_without_provider_attempt: bool = False,
    ) -> dict[str, Any]:
        """Add an honest deterministic hint after a failed/suppressed Pi attempt.

            A Provider timeout must remain visible in provenance and scoring. A
            narrow owner-gap or explicit pending-question reflex may still be
            useful inside the same window, but it is explicitly marked as a
            local fallback and never counted as a Pi intervention. The circuit
            path is also allowed to use this reflex before a Provider attempt;
            the admission denial remains visible in ``fallback_reason``.
            """

        if (
            run.policy.coach_priority_mode != "realtime"
            or run.candidates.lifecycle_refresh
            or (
                not allow_without_provider_attempt
                and run.provider.pi_coach_attempt_count <= 0
            )
        ):
            return dict(timeout_result)
        allowed_statuses = {"timed_out", "failed"}
        if allow_without_provider_attempt:
            allowed_statuses.add("protected_silent")
        result_status = str(timeout_result.get("status") or "")
        if result_status not in allowed_statuses:
            return dict(timeout_result)
        fallback_error_code = str(
            timeout_result.get("fallback_error_code") or ""
        ).strip()
        # A failed Pi response is eligible for a local hint only when the
        # Provider was actually called and the response was rejected by
        # our bounded schema/safety validator. Other orchestration errors
        # remain silent so an arbitrary exception cannot become advice.
        validation_fallback_codes = {
            "IntelligenceResponseValidationError",
            "response_validation_error",
        }
        if (
            result_status == "failed"
            and fallback_error_code not in validation_fallback_codes
        ):
            return dict(timeout_result)
        return self._ij_select_timeout_reflex(run, timeout_result, result_status, allow_without_provider_attempt)
