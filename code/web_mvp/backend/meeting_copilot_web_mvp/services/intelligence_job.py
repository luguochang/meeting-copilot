from __future__ import annotations

from typing import Any

from .intelligence_job_state import IntelligenceJobRun


class IntelligenceJobMixin:
    def _ij_prepare_durable_projection(self, run: IntelligenceJobRun) -> None:
        self._ij_discard_late_intervention(run)

        self._ij_build_agent_metrics(run)
        self._ij_attach_admission_metrics(run)
        self._ij_classify_provider_outcome(run)
        self._ij_summarize_provider_availability(run)

        self._ij_prepare_coach_decision(run)
        self._ij_bind_answer_revision(run)
        self._ij_assemble_coach_decision(run)
        self._ij_build_formal_projection(run)

    async def _default_v2_intelligence_job_handler_core(
        self,
        job: dict[str, Any],
        *,
        provider_lane_acquired: bool,
    ) -> dict[str, Any] | None:
        """Run local preflight or the Provider continuation for one job.

        ``None`` is the private sentinel indicating that the caller must
        acquire the realtime Provider lane. The continuation rebuilds this
        request after waiting, so it never relies on pre-lane evidence.
        """
        run = IntelligenceJobRun(job, provider_lane_acquired)

        if (output := await self._ij_prepare_evidence_request(run)) is not None:
            return output
        if (output := await self._ij_run_local_policy(run)) is not None:
            return output

        if not run.provider_lane_acquired:
            return None

        self._ij_prepare_provider_branches(run)

        await self._ij_execute_branches(run)

        self._ij_prepare_durable_projection(run)
        await self._ij_commit_projection(run)
        self._ij_record_projected_output(run)
        return self._ij_job_output(run)
