from __future__ import annotations

import asyncio
import time
from typing import Any, Mapping

from meeting_copilot_web_mvp.v2_persistence import IntelligenceEvidenceSuperseded

from .app_constants import _log
from .draft_projection import _overlay_realtime_provider_reservation
from .intelligence_job_state import IntelligenceJobRun


class IntelligenceCommitMixin:
    async def _ij_apply_durable_projection(self, run: IntelligenceJobRun) -> None:
        # Evaluate the production wall clock inside the worker thread that
        # owns the SQLite transaction. Computing this argument before
        # ``to_thread`` leaves a small but real late-projection window when
        # the event loop is busy.
        def apply_projection_in_worker() -> dict[str, Any]:
            return self.v2_persistence.apply_intelligence_response(
                meeting_id=run.evidence.meeting_id,
                job_id=str(run.job["id"]),
                response=run.reflex.projection_response,
                now_ms=time.time_ns() // 1_000_000,
            )

        run.policy.applied = await asyncio.to_thread(apply_projection_in_worker)
        projection_committed_at_ns = time.monotonic_ns()
        self._record_v2_provenance_stage(
            run.job,
            "persistence_commit",
            monotonic_ns=projection_committed_at_ns,
            attributes={"event": "meeting.intelligence.applied"},
        )
        self._record_v2_provenance_stage(
            run.job,
            "projection_commit",
            monotonic_ns=projection_committed_at_ns,
            attributes={"projection": "coach_and_semantic"},
        )
        self._record_v2_provenance_stage(
            run.job,
            "late_result_guard",
            monotonic_ns=projection_committed_at_ns,
            attributes={
                "outcome": (
                    "discarded"
                    if bool(run.projection.coach_decision.get("late_result_discarded"))
                    else "on_time"
                    if str(run.projection.coach_decision.get("delivery_status") or "") == "on_time"
                    else "not_applicable"
                )
            },
        )

    async def _ij_finish_projected_reservation(self, run: IntelligenceJobRun) -> None:
        if run.admission.coach_reservation is not None:
            # Only a successfully committed intelligence event completes
            # the crash-protection reservation. A late/failed projection
            # leaves its bounded reservation visible for the next worker.
            finished_reservation = await self._ij_finish_coach_reservation(
                run,
                "committed",
                "meeting.intelligence.applied",
            )
            # ``meeting.intelligence.applied`` is emitted before the
            # reservation finish event by design. Keep the synchronous
            # handler response consistent with the durable read model by
            # overlaying the authoritative finish state here; historical
            # events remain append-only and are corrected on read.
            if isinstance(finished_reservation, Mapping):
                for field in ("coach_decision", "coach_intervention", "follow_up"):
                    if field in run.policy.applied:
                        run.policy.applied[field] = _overlay_realtime_provider_reservation(
                            run.policy.applied.get(field),
                            finished_reservation,
                        )

    async def _ij_record_superseded_projection(self, run: IntelligenceJobRun) -> None:
        rejected_at_ns = time.monotonic_ns()
        self._record_v2_provenance_stage(
            run.job,
            "persistence_commit",
            status="failed",
            reason="evidence_superseded",
            monotonic_ns=rejected_at_ns,
        )
        self._record_v2_provenance_stage(
            run.job,
            "projection_commit",
            status="not_required",
            reason="persistence_rejected",
            monotonic_ns=rejected_at_ns,
        )
        self._record_v2_provenance_stage(
            run.job,
            "late_result_guard",
            monotonic_ns=rejected_at_ns,
            attributes={"outcome": "discarded_stale"},
        )
        if run.provider.pi_coach_attempt_count == 0:
            await self._ij_finish_coach_reservation(run, "released", "evidence_superseded_before_provider_attempt")

    async def _ij_record_projection_failure(self, run: IntelligenceJobRun, exc) -> None:
        failed_at_ns = time.monotonic_ns()
        self._record_v2_provenance_stage(
            run.job,
            "persistence_commit",
            status="failed",
            reason="transaction_failed",
            monotonic_ns=failed_at_ns,
        )
        self._record_v2_provenance_stage(
            run.job,
            "projection_commit",
            status="failed",
            reason="projection_failed",
            monotonic_ns=failed_at_ns,
        )
        self._record_v2_provenance_stage(
            run.job,
            "late_result_guard",
            status="unavailable",
            reason="projection_failed",
            monotonic_ns=failed_at_ns,
        )
        if run.provider.pi_coach_attempt_count == 0:
            await self._ij_finish_coach_reservation(run, "released", "projection_failed_before_provider_attempt")
        _log.error(
            "meeting.v2.intelligence_projection_failed",
            meeting_id=run.evidence.meeting_id,
            job_id=str(run.job["id"]),
            error_class=type(exc).__name__,
            error_detail=str(exc),
        )

    async def _ij_commit_projection(self, run: IntelligenceJobRun) -> None:
        # Both direct and Pi paths have completed their schema/evidence
        # validation before entering the durable projection transaction. Pi's
        # sidecar records its more precise validation duration earlier; this
        # call only fills a missing stage and keeps first-write-wins semantics.
        self._record_v2_provenance_stage(run.job, "response_validation")
        try:
            await self._ij_apply_durable_projection(run)
            await self._ij_finish_projected_reservation(run)
        except IntelligenceEvidenceSuperseded:
            await self._ij_record_superseded_projection(run)
            raise
        except Exception as exc:
            await self._ij_record_projection_failure(run, exc)
            raise

    def _ij_record_projected_output(self, run: IntelligenceJobRun) -> None:
        self._mark_v2_job_stage(
            run.job,
            "validated",
            attributes={
                "revision_count": run.policy.applied["revision_count"],
                "state_change_count": run.policy.applied["state_change_count"],
                "ttft_ms": run.execution.result["ttft_ms"],
            },
        )
        self._mark_v2_job_stage(
            run.job,
            "event_emitted",
            attributes={"state_change_count": run.policy.applied["state_change_count"]},
        )
        run.projection.applied_coach_decision = (
            dict(run.policy.applied["coach_decision"])
            if isinstance(run.policy.applied.get("coach_decision"), Mapping)
            else run.projection.coach_decision
        )
        run.projection.applied_coach_intervention = (
            dict(run.policy.applied["coach_intervention"])
            if isinstance(run.policy.applied.get("coach_intervention"), Mapping)
            else run.projection.coach_intervention
        )

    def _ij_job_output(self, run: IntelligenceJobRun) -> dict[str, Any]:
        return {
            "schema_version": "v2_realtime_intelligence_job_output.v1",
            "applied": run.policy.applied,
            "formal_event_context": run.projection.formal_event_context,
            "transport_mode": run.execution.result["transport_mode"],
            "ttft_ms": run.execution.result["ttft_ms"],
            "repair_ttft_ms": run.execution.result.get("repair_ttft_ms"),
            "provider_attempt_count": run.execution.result.get("provider_attempt_count", 1),
            "repair_attempted": run.execution.result.get("repair_attempted", False),
            "usage": run.execution.result.get("usage"),
            "model": run.execution.result.get("model"),
            "provider_availability": run.metrics.provider_availability,
            "coach": {
                "enabled": run.policy.coach_enabled,
                "triggered": run.admission.coach_triggered,
                "status": run.execution.coach_result.get("status"),
                "ttft_ms": run.execution.coach_result.get("ttft_ms"),
                "decision_latency_ms": run.execution.coach_result.get("decision_latency_ms"),
                "usage": run.execution.coach_result.get("usage"),
                "model": run.execution.coach_result.get("model"),
                "runtime_requested": (
                    run.execution.coach_result.get("runtime_requested") or run.policy.coach_runtime_requested
                ),
                "runtime_used": run.execution.coach_result.get("runtime_used"),
                "fallback_error_code": run.execution.coach_result.get("fallback_error_code"),
                "fallback_reason": run.execution.coach_result.get("fallback_reason"),
                "decision_reason": run.execution.coach_result.get("decision_reason"),
                "agent_metrics": run.execution.coach_result.get("agent_metrics"),
                "intervention": run.projection.applied_coach_intervention,
                **run.projection.applied_coach_decision,
            },
            "semantic": {
                "status": run.execution.semantic_branch_status,
                "error_class": run.execution.semantic_branch_error_class,
            },
        }
