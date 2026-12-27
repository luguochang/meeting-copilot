from __future__ import annotations

import asyncio
import time
from typing import Any, Mapping

from meeting_copilot_web_mvp.realtime_intelligence import (
    RealtimeIntelligenceResponse,
    build_local_reflex_intervention,
    realtime_coach_candidate_events,
    realtime_intelligence_batch_id,
    should_run_realtime_coach,
)

from .coach_lifecycle import _coach_decision_timing_envelope
from .intelligence_job_state import IntelligenceJobRun
from .provider_policy import _realtime_coach_soft_deadline_at_ms
from .runtime_policy import _pi_local_reflex_first_enabled


class IntelligenceLocalReflexMixin:
    def _ij_evaluate_local_reflex(self, run: IntelligenceJobRun) -> None:
        run.reflex.local_reflex_started_at_ms = time.time_ns() // 1_000_000
        # A coalesced job keeps the first final's hard deadline, but a local
        # reflex must be timed from the target evidence that made the pattern
        # actionable. FunASR can split one utterance across finals after the
        # first 2.5-second product window has elapsed; using the job's original
        # clock would then skip a zero-cost reflex over fresh, complete evidence.
        run.reflex.local_reflex_soft_deadline_at_ms = (
            _realtime_coach_soft_deadline_at_ms(
                final_committed_at_ms=run.evidence.target.get("created_at_ms"),
                fallback_created_at_ms=run.job.get("final_committed_at_ms"),
            )
            if run.policy.coach_priority_mode == "realtime"
            else None
        )
        run.reflex.local_reflex_candidates = (
            realtime_coach_candidate_events(run.evidence.request)
            if not run.provider_lane_acquired
            and run.policy.coach_enabled
            and run.policy.coach_runtime_requested == "pi"
            and run.policy.coach_priority_mode == "realtime"
            and _pi_local_reflex_first_enabled()
            and should_run_realtime_coach(run.evidence.request, requested_runtime="pi")
            and (
                run.reflex.local_reflex_soft_deadline_at_ms is None
                or run.reflex.local_reflex_started_at_ms < run.reflex.local_reflex_soft_deadline_at_ms
            )
            else ()
        )
        run.reflex.local_reflex_result = (
            build_local_reflex_intervention(
                run.evidence.request,
                run.reflex.local_reflex_candidates,
                now_ms=run.reflex.local_reflex_started_at_ms,
            )
            if not run.provider_lane_acquired
            else None
        )

    def _ij_suppress_repeated_reflex(self, run: IntelligenceJobRun) -> dict[str, Any]:
        self._mark_v2_job_stage(
            run.job,
            "validated",
            attributes={
                "revision_count": 0,
                "state_change_count": 0,
                "runtime_used": "local_reflex",
                "suppression_reason": "same_kind_active",
            },
        )
        return {
            "schema_version": "v2_realtime_intelligence_job_output.v1",
            "applied": False,
            "formal_event_context": None,
            "transport_mode": "local_reflex_cooldown_suppressed",
            "ttft_ms": None,
            "repair_ttft_ms": None,
            "provider_attempt_count": 0,
            "repair_attempted": False,
            "usage": None,
            "model": "deterministic_local_reflex.v1",
            "coach": {
                "enabled": True,
                "triggered": False,
                "status": "suppressed",
                "suppression_reason": "same_kind_active",
                "runtime_requested": "local_reflex",
                "runtime_used": "local_reflex",
                "local_reflex_kind": run.reflex.local_reflex_kind,
                "pi_provider_attempted": False,
                "intervention": None,
            },
            "semantic": {
                "status": "suppressed_by_active_local_reflex",
                "error_class": None,
            },
        }

    def _ij_prepare_reflex_decision(self, run: IntelligenceJobRun) -> None:
        local_reflex_completed_at_ms = time.time_ns() // 1_000_000
        run.reflex.local_reflex_result["timings"] = {
            "clock": "unix_epoch_ms",
            "started_at_ms": run.reflex.local_reflex_started_at_ms,
            "completed_at_ms": local_reflex_completed_at_ms,
        }
        run.reflex.local_reflex_result["decision_latency_ms"] = max(
            0.0,
            float(local_reflex_completed_at_ms - run.reflex.local_reflex_started_at_ms),
        )
        run.reflex.local_reflex_timing = _coach_decision_timing_envelope(
            run.reflex.local_reflex_result,
            fallback_started_at_ms=run.reflex.local_reflex_started_at_ms,
            fallback_completed_at_ms=local_reflex_completed_at_ms,
        )
        local_reflex_intervention = run.reflex.local_reflex_result.get("intervention")
        if local_reflex_intervention is None:
            raise RuntimeError("local reflex result is missing its intervention")
        run.reflex.intervention_payload = local_reflex_intervention.to_dict()
        run.reflex.valid_until_ms = int(run.reflex.local_reflex_result["valid_until_ms"])
        run.reflex.candidate_payloads = [candidate.to_dict() for candidate in run.reflex.local_reflex_candidates]
        run.reflex.local_reflex_decision = {
            key: run.reflex.local_reflex_result.get(key)
            for key in (
                "provenance_version",
                "origin",
                "run_id",
                "decision_id",
                "evidence_revision",
                "status",
                "status_reason",
            )
            if run.reflex.local_reflex_result.get(key) is not None
        }

    def _ij_attach_reflex_provenance(self, run: IntelligenceJobRun) -> None:
        run.reflex.local_reflex_decision.update(
            {
                "decision_reason": run.reflex.intervention_payload["why_now"],
                "meeting_id": run.evidence.meeting_id,
                "job_id": str(run.job["id"]),
                "runtime_requested": "local_reflex",
                "runtime_used": "local_reflex",
                "local_reflex_kind": run.reflex.local_reflex_kind,
                "fallback_error_code": None,
                "fallback_reason": None,
                "triggered": True,
                "pi_provider_attempted": False,
                "provider_reservation": None,
                "detected_candidate_events": run.reflex.candidate_payloads,
                "eligible_candidate_events": run.reflex.candidate_payloads,
                "cooldown_suppressed_candidate_keys": [],
                "candidate_events": run.reflex.candidate_payloads,
                "candidate_event": (
                    run.reflex.local_reflex_candidates[0].event_type if run.reflex.local_reflex_candidates else None
                ),
                "candidate_key": (
                    run.reflex.local_reflex_candidates[0].candidate_key if run.reflex.local_reflex_candidates else None
                ),
                **run.reflex.local_reflex_timing,
                "deadline_at_ms": run.job.get("deadline_at_ms"),
                "soft_deadline_at_ms": run.reflex.local_reflex_soft_deadline_at_ms,
                "delivery_status": "on_time",
                "late_result_discarded": False,
                "valid_until_ms": run.reflex.valid_until_ms,
                "lifecycle_action": "retain",
                "supersedes_decision_id": None,
                "superseded_by": None,
                "agent_metrics": {
                    "decision_latency_ms": run.reflex.local_reflex_result["decision_latency_ms"],
                },
            }
        )

    def _ij_build_reflex_projection(self, run: IntelligenceJobRun) -> None:
        run.reflex.projected_intervention = {
            **run.reflex.intervention_payload,
            "trigger": run.reflex.intervention_payload["event_type"],
            "next_move": run.reflex.intervention_payload["say_this"],
            **run.reflex.local_reflex_decision,
        }
        run.reflex.projection_response = {
            **RealtimeIntelligenceResponse((), None, (), None).to_dict(),
            "coach_intervention": run.reflex.projected_intervention,
            "coach_decision": run.reflex.local_reflex_decision,
        }
        run.reflex.local_reflex_event_context = {
            "schema_version": "local_reflex_formal_event_context.v1",
            "source": "local_reflex",
            "job_id": str(run.job["id"]),
            "batch_id": realtime_intelligence_batch_id(run.evidence.request),
            "provider": "local_reflex",
            "model": "deterministic_local_reflex.v1",
            "llm_called": False,
            "llm_call_status": "not_called",
            "origin": "local_reflex",
            "runtime_used": "local_reflex",
            "local_reflex_kind": run.reflex.local_reflex_kind,
            "pi_provider_attempted": False,
            "evidence": {
                "segment_ids": run.reflex.intervention_payload["evidence_segment_ids"],
                "quote": run.reflex.intervention_payload["evidence_quote"],
                "state_revision": run.evidence.request.state_revision,
                "evidence_hash": str(run.evidence.target.get("evidence_hash") or "") or None,
            },
        }

    async def _ij_apply_reflex_projection(self, run: IntelligenceJobRun) -> None:
        def apply_local_reflex_in_worker() -> dict[str, Any]:
            return self.v2_persistence.apply_intelligence_response(
                meeting_id=run.evidence.meeting_id,
                job_id=str(run.job["id"]),
                response=run.reflex.projection_response,
                now_ms=time.time_ns() // 1_000_000,
                event_context=run.reflex.local_reflex_event_context,
            )

        run.policy.applied = await asyncio.to_thread(apply_local_reflex_in_worker)
        run.reflex.applied_decision = (
            dict(run.policy.applied["coach_decision"])
            if isinstance(run.policy.applied.get("coach_decision"), Mapping)
            else run.reflex.local_reflex_decision
        )
        run.reflex.applied_intervention = (
            dict(run.policy.applied["coach_intervention"])
            if isinstance(run.policy.applied.get("coach_intervention"), Mapping)
            else run.reflex.projected_intervention
        )
        self._mark_v2_job_stage(
            run.job,
            "validated",
            attributes={
                "revision_count": 0,
                "state_change_count": 0,
                "runtime_used": "local_reflex",
            },
        )
        self._mark_v2_job_stage(
            run.job,
            "event_emitted",
            attributes={
                "state_change_count": 0,
                "runtime_used": "local_reflex",
            },
        )

    def _ij_reflex_output(self, run: IntelligenceJobRun) -> dict[str, Any]:
        return {
            "schema_version": "v2_realtime_intelligence_job_output.v1",
            "applied": run.policy.applied,
            "formal_event_context": run.reflex.local_reflex_event_context,
            "transport_mode": "local_reflex",
            "ttft_ms": None,
            "repair_ttft_ms": None,
            "provider_attempt_count": 0,
            "repair_attempted": False,
            "usage": None,
            "model": "deterministic_local_reflex.v1",
            "coach": {
                "enabled": True,
                "triggered": True,
                "status": "intervention",
                "ttft_ms": None,
                "decision_latency_ms": run.reflex.local_reflex_result["decision_latency_ms"],
                "usage": None,
                "model": "deterministic_local_reflex.v1",
                "runtime_requested": "local_reflex",
                "runtime_used": "local_reflex",
                "local_reflex_kind": run.reflex.local_reflex_kind,
                "fallback_error_code": None,
                "fallback_reason": None,
                "decision_reason": run.reflex.intervention_payload["why_now"],
                "agent_metrics": run.reflex.local_reflex_decision["agent_metrics"],
                "intervention": run.reflex.applied_intervention,
                **run.reflex.applied_decision,
            },
            "semantic": {
                "status": "suppressed_by_local_reflex",
                "error_class": None,
            },
        }

    async def _ij_project_local_reflex(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        if run.reflex.local_reflex_result is not None:
            run.reflex.local_reflex_kind = str(run.reflex.local_reflex_result.get("local_reflex_kind") or "").strip()
            active_local_reflex_kind = self.v2_persistence.active_local_reflex_kind(
                run.evidence.meeting_id,
                now_ms=run.reflex.local_reflex_started_at_ms,
            )
            if active_local_reflex_kind == run.reflex.local_reflex_kind:
                return self._ij_suppress_repeated_reflex(run)
            if active_local_reflex_kind != run.reflex.local_reflex_kind:
                self._ij_prepare_reflex_decision(run)
                self._ij_attach_reflex_provenance(run)
                self._ij_build_reflex_projection(run)

                await self._ij_apply_reflex_projection(run)
                return self._ij_reflex_output(run)
        return None
