from __future__ import annotations

from typing import Any

from .intelligence_job_state import IntelligenceJobRun
from .runtime_tasks import _pi_priority_intelligence_result


class IntelligenceExecutionMixin:
    async def _ij_execute_branches(self, run: IntelligenceJobRun) -> None:
        run.execution.coach_result: dict[str, Any]
        run.execution.semantic_branch_status = "completed"
        run.execution.semantic_branch_error_class: str | None = None
        if run.admission.coach_triggered and run.policy.coach_runtime_requested == "pi":
            await self._ij_evaluate_priority_pi(run)

            await self._ij_settle_pi_outcome(run)

            self._ij_finish_priority_result(run)
        elif run.admission.coach_triggered:
            await self._ij_evaluate_parallel_branches(run)
            self._ij_accept_parallel_coach_result(run)
        else:
            await self._ij_evaluate_semantic_branch(run)
            self._ij_build_suppressed_decision(run)
            if run.admission.coach_circuit_suppressed:
                self._ij_apply_circuit_suppression(run)
            elif run.admission.coach_reservation_suppressed:
                self._ij_apply_reservation_suppression(run)
            elif run.admission.coach_budget_exhausted:
                self._ij_apply_budget_suppression(run)
                # Once a Pi candidate is detected but the absolute deadline
                # leaves less than the minimum safe Provider budget, neither
                # Pi nor the same-gateway semantic lane may start. Emit the
                # schema-valid empty semantic envelope directly so the normal
                # durable projection and worker completion path still run.
                run.execution.semantic_branch_status = "suppressed_by_realtime_deadline"
                run.execution.result = _pi_priority_intelligence_result(
                    coach_result=run.execution.coach_result,
                    model=run.provider.config.model,
                )
                run.execution.result.update(
                    {
                        "fallback_reason": run.execution.semantic_branch_status,
                        "finish_reason": run.execution.semantic_branch_status,
                        "semantic_branch_status": run.execution.semantic_branch_status,
                    }
                )

    def _ij_prepare_provider_branches(self, run: IntelligenceJobRun) -> None:
        self._ij_open_provider(run)
        self._ij_initialize_attempt_trace(run)

        self._ij_initialize_branch_providers(run)

        self._ij_detect_coach_candidates(run)
        self._ij_detect_lifecycle_refresh(run)
        self._ij_apply_episode_cooldowns(run)
        self._ij_audit_eligible_candidates(run)
        self._ij_sample_provider_budget(run)
        self._ij_admit_provider_circuit(run)
        self._ij_select_coach_lane(run)

        self._ij_trace_candidate_admission(run)

        self._ij_reserve_coach_episode(run)
