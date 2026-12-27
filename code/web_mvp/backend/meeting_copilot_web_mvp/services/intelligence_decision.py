from __future__ import annotations

import time
from typing import Any, Mapping

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.pipeline_trace import observe_provider_timing
from meeting_copilot_web_mvp.realtime_intelligence import (
    build_llm_first_event_context,
    realtime_intelligence_batch_id,
)

from .app_constants import REALTIME_COACH_SOFT_CUTOFF_MS
from .coach_constants import COACH_HISTORY_LIMIT, COACH_INTERVENTION_VALIDITY_MS
from .coach_history import _bounded_formal_coach_history
from .coach_lifecycle import _coach_decision_timing_envelope
from .coach_metrics import _public_coach_agent_metrics
from .intelligence_job_state import IntelligenceJobRun


class IntelligenceDecisionMixin:
    def _ij_prepare_coach_decision(self, run: IntelligenceJobRun) -> None:
        run.projection.completed_at_ms = time.time_ns() // 1_000_000
        run.projection.soft_cutoff_elapsed_ms = None
        if run.provider.soft_deadline_at_ms is not None:
            soft_origin_at_ms = (
                int(run.evidence.request_metadata["frozen_at_ms"])
                if run.evidence.request_metadata.get("automatic_direct") is True
                else run.provider.soft_deadline_at_ms - REALTIME_COACH_SOFT_CUTOFF_MS
            )
            run.projection.soft_cutoff_elapsed_ms = max(0, run.projection.completed_at_ms - soft_origin_at_ms)
            run.metrics.agent_metrics["soft_cutoff_elapsed_ms"] = run.projection.soft_cutoff_elapsed_ms
            if run.execution.coach_result.get("soft_cutoff_triggered"):
                run.metrics.agent_metrics["soft_timeout_projection_at_ms"] = None
            run.execution.coach_result["agent_metrics"] = run.metrics.agent_metrics
        run.projection.coach_timing = _coach_decision_timing_envelope(
            run.execution.coach_result,
            fallback_started_at_ms=run.candidates.coach_evaluation_started_at_ms,
            fallback_completed_at_ms=run.projection.completed_at_ms,
        )
        intervention = run.execution.coach_result.get("intervention")
        run.reflex.intervention_payload = intervention.to_dict() if intervention is not None else None
        # A direct fallback does not prove that Pi reached its Provider. All
        # other Pi outcomes with a completed pre-attempt callback (including
        # Provider errors/timeouts) consumed an actual Pi attempt.
        run.projection.pi_provider_attempted = bool(
            run.policy.coach_runtime_requested == "pi"
            and run.provider.pi_coach_attempt_count > 0
            and str(run.execution.coach_result.get("runtime_used") or "").strip().lower() != "direct"
        )
        provenance_keys = (
            "provenance_version",
            "origin",
            "run_id",
            "decision_id",
            "evidence_revision",
            "provider_lane",
            "status",
            "status_reason",
            "decision_reason",
        )
        run.projection.coach_decision = {
            key: run.execution.coach_result.get(key)
            for key in provenance_keys
            if run.execution.coach_result.get(key) is not None
        }
        run.projection.public_agent_metrics = _public_coach_agent_metrics(run.metrics.agent_metrics)

    def _ij_bind_answer_revision(self, run: IntelligenceJobRun) -> None:
        run.projection.prompt_profile = str(run.projection.public_agent_metrics.get("prompt_profile") or "").strip()
        run.projection.deep_answer_id = (
            str(run.evidence.current_answer.get("suggestion_id") or "").strip()
            if run.projection.prompt_profile == "deep_answer" and run.evidence.current_answer is not None
            else ""
        )
        previous_deep_revision: Mapping[str, Any] | None = None
        if run.projection.deep_answer_id:
            previous_deep_revision = next(
                (
                    item
                    for item in reversed(
                        _bounded_formal_coach_history(
                            self._all_v2_formal_events(run.evidence.meeting_id),
                            limit=COACH_HISTORY_LIMIT,
                        )
                    )
                    if str(item.get("prompt_profile") or "") == "deep_answer"
                    and str(item.get("answer_id") or "") == run.projection.deep_answer_id
                    and str(item.get("status") or "") == "intervention"
                    and not str(item.get("superseded_by") or "").strip()
                ),
                None,
            )
        run.projection.deep_revision = (
            (int(previous_deep_revision.get("revision") or 1) + 1 if previous_deep_revision is not None else 1)
            if run.projection.deep_answer_id
            else None
        )
        run.projection.supersedes_deep_decision_id = (
            str(previous_deep_revision.get("decision_id") or "").strip() or None
            if previous_deep_revision is not None
            and str(run.execution.coach_result.get("status") or "") == "intervention"
            else None
        )

    def _ij_decision_provider_fields(self, run: IntelligenceJobRun) -> dict[str, Any]:
        return {
            "meeting_id": run.evidence.meeting_id,
            "job_id": str(run.job["id"]),
            "runtime_requested": (
                run.execution.coach_result.get("runtime_requested") or run.policy.coach_runtime_requested
            ),
            "runtime_used": run.execution.coach_result.get("runtime_used"),
            "fallback_error_code": run.execution.coach_result.get("fallback_error_code"),
            "fallback_reason": run.execution.coach_result.get("fallback_reason"),
            "triggered": run.admission.coach_triggered,
            "pi_provider_attempted": run.projection.pi_provider_attempted,
            "llm_called": run.metrics.provider_attempted,
            "llm_call_status": "called" if run.metrics.provider_attempted else "not_called",
            "provider_access_scope": run.admission.provider_access_scope,
            "circuit_scope_bypassed": None,
            "provider_availability": dict(run.metrics.provider_availability),
            "durable_terminal_status": run.metrics.provider_terminal_status,
            "durable_terminal_reason": run.metrics.provider_terminal_reason,
            "provider_reservation": dict(run.admission.coach_reservation_audit)
            if run.admission.coach_reservation_audit
            else None,
        }

    def _ij_decision_candidate_fields(self, run: IntelligenceJobRun) -> dict[str, Any]:
        return {
            "detected_candidate_events": list(run.candidates.coach_candidate_payloads.values()),
            "eligible_candidate_events": run.candidates.eligible_coach_audit_payloads,
            "cooldown_suppressed_candidate_keys": list(run.candidates.cooldown_suppressed_candidate_keys),
            # Compatibility alias for consumers that predate the complete
            # detected/eligible/suppressed cooldown audit envelope.
            "candidate_events": run.candidates.eligible_coach_candidate_payloads,
            "candidate_event": run.candidates.coach_candidates[0].event_type
            if run.candidates.coach_candidates
            else None,
            "candidate_key": run.candidates.coach_candidates[0].candidate_key
            if run.candidates.coach_candidates
            else None,
            "candidate_episode_id": (
                run.candidates.eligible_coach_candidate_payloads[0]["episode_id"]
                if run.candidates.eligible_coach_candidate_payloads
                else None
            ),
            "candidate_priority": (
                run.candidates.eligible_coach_candidate_payloads[0]["candidate_priority"]
                if run.candidates.eligible_coach_candidate_payloads
                else None
            ),
        }

    def _ij_decision_timing_fields(self, run: IntelligenceJobRun) -> dict[str, Any]:
        return {
            **run.projection.coach_timing,
            "deadline_at_ms": run.job.get("deadline_at_ms"),
            "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
            "soft_cutoff_elapsed_ms": run.projection.soft_cutoff_elapsed_ms,
            "soft_timeout_projection_at_ms": (
                run.projection.completed_at_ms if run.execution.coach_result.get("soft_cutoff_triggered") else None
            ),
            "delivery_status": (
                str(run.execution.coach_result.get("delivery_status") or "too_late")
                if run.execution.coach_result.get("soft_cutoff_triggered")
                else "on_time"
                if str(run.execution.coach_result.get("status") or "") == "intervention"
                else "not_applicable"
            ),
            "late_result_discarded": bool(run.execution.coach_result.get("late_result_discarded")),
            # Keep the safe phase metrics in the formal decision so the
            # public snapshot/event/replay path can explain latency and
            # budget outcomes without opening private job output.
            "agent_metrics": run.projection.public_agent_metrics,
            "prompt_profile": run.projection.prompt_profile or None,
            "answer_id": run.projection.deep_answer_id or None,
            "revision": run.projection.deep_revision,
            "trigger_type": run.evidence.trigger_type,
            "user_request": (str(run.job.get("user_request") or "")[:2_000] or None),
        }

    def _ij_decision_lifecycle_fields(self, run: IntelligenceJobRun) -> dict[str, Any]:
        return {
            # Validity belongs to the decision envelope, including an
            # explicit silent decision. This makes audit/replay consumers
            # able to distinguish an active silence from an old one.
            "valid_until_ms": (
                None
                if run.projection.prompt_profile == "deep_answer"
                else int(run.evidence.request_metadata["frozen_at_ms"]) + 30_000
                if run.evidence.request_metadata.get("automatic_direct") is True
                else run.projection.coach_timing["completed_at_ms"] + COACH_INTERVENTION_VALIDITY_MS
            ),
            **(
                {
                    "frozen_at_ms": run.evidence.request_metadata["frozen_at_ms"],
                    "proposal_contract": run.evidence.request_metadata.get("proposal_contract"),
                }
                if run.evidence.request_metadata.get("automatic_direct") is True
                else {}
            ),
            "lifecycle_action": {
                "intervention": "retain",
                "stale": "retract",
                "timed_out": "deprioritize",
                "failed": "deprioritize",
                "protected_silent": "deprioritize",
                "not_triggered": "deprioritize",
            }.get(str(run.execution.coach_result.get("status") or "protected_silent"), "deprioritize"),
            "supersedes_decision_id": run.projection.supersedes_deep_decision_id,
            "superseded_by": None,
            "lifecycle_refresh": bool(run.execution.coach_result.get("lifecycle_refresh")),
            "lifecycle_refresh_previous_decision_id": (
                str(run.execution.coach_result.get("lifecycle_refresh_previous_decision_id") or "") or None
            ),
            "lifecycle_refresh_evidence_segment_ids": list(
                run.execution.coach_result.get("lifecycle_refresh_evidence_segment_ids") or []
            ),
            "lifecycle_refresh_evidence_quote": (
                str(run.execution.coach_result.get("lifecycle_refresh_evidence_quote") or "")[:2_000] or None
            ),
        }

    def _ij_assemble_coach_decision(self, run: IntelligenceJobRun) -> None:
        run.projection.coach_decision.update(
            {
                **self._ij_decision_provider_fields(run),
                **self._ij_decision_candidate_fields(run),
                **self._ij_decision_timing_fields(run),
                **self._ij_decision_lifecycle_fields(run),
            }
        )

    def _ij_build_formal_projection(self, run: IntelligenceJobRun) -> None:
        run.projection.coach_intervention = (
            {
                **run.reflex.intervention_payload,
                "trigger": run.reflex.intervention_payload["event_type"],
                "next_move": run.reflex.intervention_payload.get("say_this") or run.reflex.intervention_payload["recommendation"],
                "say_this": run.reflex.intervention_payload.get("say_this") or run.reflex.intervention_payload["recommendation"],
                "why_now": run.reflex.intervention_payload.get("why_now") or run.reflex.intervention_payload["reason"],
                **run.projection.coach_decision,
            }
            if run.reflex.intervention_payload is not None
            else None
        )
        run.reflex.projection_response = {
            **run.execution.result["response"].to_dict(),
            "coach_intervention": run.projection.coach_intervention,
            "coach_decision": run.projection.coach_decision,
            "host_evidence": run.execution.coach_result.get("host_evidence", []) if run.projection.coach_intervention is not None else [],
            "source_evidence": run.execution.coach_result.get("source_evidence", []) if run.projection.coach_intervention is not None else [],
            "input_context": run.evidence.request.input_context,
            **({"current_need": run.execution.coach_result["current_need"]}
               if run.evidence.request.request_metadata.get("current_need_contract") == "participation_need.v1"
               and isinstance(run.execution.coach_result.get("current_need"), Mapping) else {}),
        }
        run.projection.formal_event_context = build_llm_first_event_context(
            request=run.evidence.request,
            response=run.execution.result["response"],
            job_id=str(run.job["id"]),
            batch_id=realtime_intelligence_batch_id(run.evidence.request),
            provider=llm_service.provider_identifier(run.provider.config),
            model=str(run.execution.result.get("model") or run.provider.config.model),
            evidence_hash=str(run.evidence.target.get("evidence_hash") or "") or None,
        )
        run.projection.formal_event_context["semantic_branch_status"] = run.execution.semantic_branch_status
        run.projection.formal_event_context["llm_called"] = run.metrics.provider_attempted
        run.projection.formal_event_context["llm_call_status"] = (
            "called" if run.metrics.provider_attempted else "not_called"
        )
        run.projection.formal_event_context["provider_availability"] = dict(run.metrics.provider_availability)
        self.app.state.llm_first_event_contexts[str(run.job["id"])] = run.projection.formal_event_context
        observe_provider_timing(
            self.pipeline_traces,
            trace_id=str(run.job["id"]),
            meeting_id=run.evidence.meeting_id,
            job_id=str(run.job["id"]),
            generation_id=str(run.job.get("generation_id") or "") or None,
            timings=run.execution.result.get("timings"),
            provider_attempt_count=max(
                1,
                int(run.execution.result.get("provider_attempt_count") or run.metrics.provider_attempt_count or 1),
            ),
        )
