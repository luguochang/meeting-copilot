from __future__ import annotations

from .derivation_policy import _ensure_llm_provider_allowed_for_derivation


class ProjectAdmissionMixin:
    async def _run_memory_reconcile_with_admission(self, callback, payload, job):
        from ..project_reconcile_admission import execute_reconcile

        return await execute_reconcile(
            callback,
            payload,
            job,
            lanes=self.llm_lane_locks,
            provider_lanes=self.provider_lane_registry,
            enforce_budget=self._enforce_llm_budget,
            record_usage=self._record_llm_usage,
            purpose="memory_reconcile",
            validate_config=lambda config: _ensure_llm_provider_allowed_for_derivation(
                config, allow_non_acceptance_execution=False
            ),
        )

    async def _run_preparation_with_admission(self, callback, payload, job):
        from ..project_reconcile_admission import execute_reconcile

        return await execute_reconcile(
            callback,
            payload,
            job,
            lanes=self.llm_lane_locks,
            provider_lanes=self.provider_lane_registry,
            enforce_budget=self._enforce_llm_budget,
            record_usage=self._record_llm_usage,
            purpose="meeting_preparation",
            validate_config=lambda config: _ensure_llm_provider_allowed_for_derivation(
                config, allow_non_acceptance_execution=False
            ),
        )
