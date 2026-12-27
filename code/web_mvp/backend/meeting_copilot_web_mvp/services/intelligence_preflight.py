from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp.pi_coach_runtime import configured_coach_runtime

from .intelligence_job_state import IntelligenceJobRun


class IntelligencePreflightMixin:
    async def _ij_prepare_evidence_request(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        self._ij_identify_job(run)
        self._ij_locate_evidence(run)
        self._ij_validate_evidence(run)
        if (output := self._ij_load_due_source(run)) is not None:
            return output
        self._ij_resolve_current_answer(run)
        self._ij_build_rolling_state(run)
        self._ij_select_retrieval_context(run)
        await self._ij_load_material_context(run)
        self._ij_build_request(run)
        return None

    async def _ij_run_local_policy(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        if (output := self._ij_admit_due_request(run)) is not None:
            return output
        if (output := self._ij_admit_ready_answer(run)) is not None:
            return output
        run.policy.coach_runtime_requested = configured_coach_runtime()
        if (output := self._ij_admit_delta_answer(run)) is not None:
            return output
        if (output := self._ij_admit_background_work(run)) is not None:
            return output
        self._ij_evaluate_local_reflex(run)
        if (output := await self._ij_project_local_reflex(run)) is not None:
            return output
        return None
