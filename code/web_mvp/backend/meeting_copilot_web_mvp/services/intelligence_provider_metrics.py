from __future__ import annotations

import time
from typing import Mapping

from meeting_copilot_web_mvp.realtime_provider_circuit import classify_realtime_provider_failure

from .app_constants import REALTIME_PROVIDER_AVAILABILITY_POLICY_VERSION
from .intelligence_job_state import IntelligenceJobRun


class IntelligenceProviderMetricsMixin:
    def _ij_discard_late_intervention(self, run: IntelligenceJobRun) -> None:
        # A result that reaches orchestration after the product window must
        # never become a visible intervention. Convert it to the same silent
        # timeout envelope before building the durable response.
        run.metrics.soft_cutoff_reached_before_projection = bool(
            run.provider.soft_deadline_at_ms is not None
            and time.time_ns() // 1_000_000 >= run.provider.soft_deadline_at_ms
        )
        if (
            run.policy.coach_runtime_requested == "pi"
            and run.candidates.coach_would_trigger
            and run.metrics.soft_cutoff_reached_before_projection
            and str(run.execution.coach_result.get("status") or "") == "intervention"
            and str(run.execution.coach_result.get("runtime_used") or "").strip().lower() != "local_reflex"
        ):
            run.execution.coach_result = self._ij_build_soft_timeout_result(run, error_code="soft_deadline_exceeded")
            run.execution.deadline_timeout_projected = True

    def _ij_build_agent_metrics(self, run: IntelligenceJobRun) -> None:
        run.metrics.agent_metrics = (
            dict(run.execution.coach_result.get("agent_metrics"))
            if isinstance(run.execution.coach_result.get("agent_metrics"), Mapping)
            else {}
        )
        run.metrics.agent_metrics.update(
            {
                "job_queue_latency_ms": max(
                    0,
                    run.candidates.coach_evaluation_started_at_ms
                    - int(run.job.get("created_at_ms") or run.candidates.coach_evaluation_started_at_ms),
                ),
                "job_budget_remaining_at_coach_start_ms": run.candidates.job_budget_remaining_at_coach_start_ms,
                "soft_budget_remaining_at_coach_start_ms": run.candidates.soft_budget_remaining_at_coach_start_ms,
                "soft_provider_budget_ms": run.candidates.soft_provider_budget_ms,
                "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
                "soft_cutoff_triggered": bool(
                    run.execution.coach_result.get("soft_cutoff_triggered")
                    or run.metrics.soft_cutoff_reached_before_projection
                ),
                "late_result_discarded": bool(run.execution.coach_result.get("late_result_discarded")),
                "provider_timeout_ms": run.candidates.coach_provider_timeout_ms,
                "correction_lane_active_at_coach_start": run.candidates.correction_lane_active_at_coach_start,
                "semantic_branch_status": run.execution.semantic_branch_status,
                "semantic_branch_error_class": run.execution.semantic_branch_error_class,
                "provider_availability_policy": REALTIME_PROVIDER_AVAILABILITY_POLICY_VERSION,
                "provider_access_scope": run.admission.provider_access_scope,
                "provider_attempted": bool(
                    run.provider.semantic_provider_attempt_count + run.provider.coach_provider_attempt_count
                ),
                "provider_attempt_count": (
                    run.provider.semantic_provider_attempt_count + run.provider.coach_provider_attempt_count
                ),
            }
        )

    def _ij_attach_admission_metrics(self, run: IntelligenceJobRun) -> None:
        if run.admission.coach_reservation_audit:
            run.metrics.agent_metrics.update(
                {
                    "realtime_provider_reservation_id": run.admission.coach_reservation_audit.get("reservation_id"),
                    "realtime_provider_reservation_status": run.admission.coach_reservation_audit.get("status"),
                    "realtime_provider_reservation_idempotent": bool(
                        run.admission.coach_reservation_audit.get("idempotent")
                    ),
                    "realtime_provider_reservation_attempt_generation": run.admission.coach_reservation_audit.get(
                        "attempt_generation"
                    ),
                    "realtime_provider_reservation_attempt_token": run.admission.coach_reservation_audit.get(
                        "attempt_token"
                    ),
                    "realtime_provider_reservation_priority": run.admission.coach_reservation_audit.get("priority"),
                    "realtime_provider_reservation_expires_at_ms": run.admission.coach_reservation_audit.get(
                        "expires_at_ms"
                    ),
                    "realtime_provider_reservation_reason": run.admission.coach_reservation_audit.get("finish_reason"),
                }
            )
        if run.admission.coach_circuit_admission is not None:
            circuit_snapshot = run.admission.provider_circuit.snapshot(run.admission.realtime_circuit_identity)
            run.metrics.agent_metrics.update(
                {
                    "realtime_circuit_state": circuit_snapshot.state,
                    "realtime_circuit_reason": (
                        str(run.admission.coach_circuit_reason or run.admission.coach_circuit_admission.snapshot.reason)
                        if run.admission.coach_circuit_suppressed
                        else circuit_snapshot.reason
                    ),
                    "realtime_circuit_failure_count": circuit_snapshot.failure_count,
                    "realtime_circuit_retry_after_ms": circuit_snapshot.retry_after_ms,
                    "realtime_circuit_half_open": circuit_snapshot.half_open,
                    "realtime_circuit_identity_generation": circuit_snapshot.identity_generation,
                    "realtime_circuit_last_failure_class": circuit_snapshot.last_failure_class,
                    "realtime_circuit_admitted": bool(
                        run.admission.coach_circuit_admission.admitted
                        if run.admission.coach_circuit_admission is not None
                        else False
                    ),
                }
            )

    def _ij_classify_provider_outcome(self, run: IntelligenceJobRun) -> None:
        run.metrics.provider_attempt_count = (
            run.provider.semantic_provider_attempt_count + run.provider.coach_provider_attempt_count
        )
        run.metrics.provider_attempted = run.metrics.provider_attempt_count > 0
        provider_failure_class = classify_realtime_provider_failure(run.execution.coach_result)
        if run.admission.coach_circuit_suppressed:
            run.metrics.provider_terminal_status = "denied"
            run.metrics.provider_terminal_reason = str(
                run.admission.coach_circuit_reason or "realtime_provider_circuit_open"
            )
        elif run.metrics.provider_attempted and provider_failure_class is not None:
            run.metrics.provider_terminal_status = "failed"
            run.metrics.provider_terminal_reason = f"provider_{provider_failure_class}"
        elif run.metrics.provider_attempted and str(run.execution.coach_result.get("status") or "") == "failed":
            run.metrics.provider_terminal_status = "failed"
            run.metrics.provider_terminal_reason = str(
                run.execution.coach_result.get("status_reason") or "provider_result_failed"
            )[:128]
        elif run.metrics.provider_attempted:
            run.metrics.provider_terminal_status = "completed"
            run.metrics.provider_terminal_reason = "provider_completed"
        else:
            run.metrics.provider_terminal_status = "not_attempted"
            run.metrics.provider_terminal_reason = str(
                run.admission.coach_reservation_reason
                or run.execution.coach_result.get("status_reason")
                or "provider_not_required"
            )[:128]
        run.metrics.provider_circuit_snapshot = run.admission.provider_circuit.snapshot(
            run.admission.realtime_circuit_identity
        )

    def _ij_summarize_provider_availability(self, run: IntelligenceJobRun) -> None:
        run.metrics.provider_availability = {
            "policy_version": REALTIME_PROVIDER_AVAILABILITY_POLICY_VERSION,
            "scope": run.admission.provider_access_scope,
            "admitted": bool(
                run.admission.coach_circuit_admission.admitted
                if run.admission.coach_circuit_admission is not None
                else False
            ),
            "provider_attempted": run.metrics.provider_attempted,
            "provider_attempt_count": run.metrics.provider_attempt_count,
            "circuit_scope_bypassed": None,
            "admission_state": (
                run.admission.coach_circuit_admission.snapshot.state
                if run.admission.coach_circuit_admission is not None
                else None
            ),
            "admission_reason": (
                str(run.admission.coach_circuit_reason or run.admission.coach_circuit_admission.snapshot.reason)
                if run.admission.coach_circuit_admission is not None
                else None
            ),
            "terminal_status": run.metrics.provider_terminal_status,
            "terminal_reason": run.metrics.provider_terminal_reason,
            "final_circuit_state": run.metrics.provider_circuit_snapshot.state,
            "final_failure_count": run.metrics.provider_circuit_snapshot.failure_count,
            "final_failure_class": run.metrics.provider_circuit_snapshot.last_failure_class,
        }
        run.metrics.agent_metrics.update(
            {
                "provider_availability_terminal": run.metrics.provider_terminal_status,
                "provider_availability_terminal_reason": run.metrics.provider_terminal_reason,
            }
        )
        run.execution.coach_result["agent_metrics"] = run.metrics.agent_metrics
