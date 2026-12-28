from __future__ import annotations

import hashlib
import time
from typing import Any

from meeting_copilot_web_mvp.realtime_intelligence import (
    CoachCandidateEvent,
    realtime_coach_candidate_events,
    should_run_realtime_coach,
)

from .app_constants import REALTIME_COACH_MIN_PROVIDER_BUDGET_MS
from .coach_candidates import _coach_candidate_payloads, _latest_active_pi_coach_intervention
from .coach_constants import COACH_CANDIDATE_COOLDOWN_MS
from .coach_lifecycle import _partition_coach_candidates, _pi_lifecycle_resolution_signal
from .intelligence_job_state import IntelligenceJobRun
from .provider_policy import (
    _acquire_direct_semantic_provider_admission,
    _realtime_coach_budget_ms,
    _realtime_coach_soft_budget_ms,
    _realtime_provider_identity,
)


class IntelligenceCandidatePolicyMixin:
    def _ij_detect_coach_candidates(self, run: IntelligenceJobRun) -> None:
        run.candidates.coach_gate_open = run.policy.coach_enabled and should_run_realtime_coach(
            run.evidence.request,
            requested_runtime=run.policy.coach_runtime_requested,
        )
        run.candidates.detected_coach_candidates = (
            realtime_coach_candidate_events(run.evidence.request)
            if run.candidates.coach_gate_open and not run.evidence.participation
            else ()
        )
        # A resolving utterance is deliberately a negative result for the
        # ordinary candidate detector.  When it closes the latest still-active
        # Pi card, however, we need one bounded Provider decision to record
        # the lifecycle transition and supersede that card.  Evaluate this
        # signal even when the detector also emits a new action candidate:
        # natural answers often contain an action-shaped sentence, and that
        # candidate must not send an already-resolved episode down the slower
        # semantic path.
        run.candidates.lifecycle_refresh = False
        run.candidates.lifecycle_previous_decision: dict[str, Any] | None = None

    def _ij_detect_lifecycle_refresh(self, run: IntelligenceJobRun) -> None:
        if (
            run.provider_lane_acquired
            and run.policy.coach_enabled
            and run.policy.coach_runtime_requested == "pi"
            and not run.evidence.participation
        ):
            active_lifecycle = _latest_active_pi_coach_intervention(
                self.v2_persistence,
                run.evidence.meeting_id,
                now_ms=time.time_ns() // 1_000_000,
            )
            if active_lifecycle is not None:
                candidate_decision, candidate_intervention = active_lifecycle
                if _pi_lifecycle_resolution_signal(run.evidence.request, candidate_intervention):
                    run.candidates.lifecycle_refresh = True
                    run.candidates.lifecycle_previous_decision = candidate_decision
                    lifecycle_candidate_key = (
                        "lifecycle-resolution:"
                        + hashlib.sha256(
                            "|".join(
                                [
                                    str(candidate_decision.get("decision_id") or ""),
                                    *(paragraph.id for paragraph in run.evidence.request.new_paragraphs),
                                ]
                            ).encode("utf-8")
                        ).hexdigest()[:32]
                    )
                    # A lifecycle refresh supersedes ordinary candidates for
                    # this evidence batch.  Keeping both would allow the
                    # resolved action to create a second visible card.
                    run.candidates.detected_coach_candidates = (
                        CoachCandidateEvent(
                            event_type="missing_next_step",
                            evidence_segment_ids=tuple(
                                paragraph.id for paragraph in run.evidence.request.new_paragraphs
                            ),
                            reason="新证据可能已关闭此前 Pi 干预，需要记录生命周期变化。",
                            candidate_key=lifecycle_candidate_key,
                        ),
                    )
                    run.candidates.coach_gate_open = True

    def _ij_apply_episode_cooldowns(self, run: IntelligenceJobRun) -> None:
        coach_episode_sampled_at_ms = time.time_ns() // 1_000_000
        recent_coach_episode_descriptors = (
            self.v2_persistence.recent_coach_episode_descriptors(
                run.evidence.meeting_id,
                since_ms=max(
                    0,
                    coach_episode_sampled_at_ms - COACH_CANDIDATE_COOLDOWN_MS,
                ),
                now_ms=coach_episode_sampled_at_ms,
            )
            if run.policy.coach_runtime_requested == "pi" and run.candidates.detected_coach_candidates
            else []
        )
        run.candidates.coach_candidate_payloads = _coach_candidate_payloads(
            run.candidates.detected_coach_candidates,
            request=run.evidence.request,
            recent_episode_descriptors=recent_coach_episode_descriptors,
        )
        run.candidates.coach_candidates = run.candidates.detected_coach_candidates
        cooled_episode_priorities: dict[str, int] = {}
        run.candidates.cooldown_suppressed_candidate_keys: tuple[str, ...] = ()
        if (
            run.policy.coach_runtime_requested == "pi"
            and run.candidates.coach_candidates
            and not run.candidates.lifecycle_refresh
        ):
            run.policy.now_ms = coach_episode_sampled_at_ms
            cooled_episode_priorities = self.v2_persistence.recent_coach_episode_priorities(
                run.evidence.meeting_id,
                since_ms=max(0, run.policy.now_ms - COACH_CANDIDATE_COOLDOWN_MS),
                now_ms=run.policy.now_ms,
            )
            run.candidates.coach_candidates, run.candidates.cooldown_suppressed_candidate_keys = (
                _partition_coach_candidates(
                    run.candidates.detected_coach_candidates,
                    candidate_payloads=run.candidates.coach_candidate_payloads,
                    cooled_episode_priorities=cooled_episode_priorities,
                )
            )
        run.candidates.eligible_coach_candidate_payloads = [
            run.candidates.coach_candidate_payloads[item.candidate_key] for item in run.candidates.coach_candidates
        ]
        run.candidates.eligible_coach_audit_payloads = list(run.candidates.eligible_coach_candidate_payloads)

    def _ij_audit_eligible_candidates(self, run: IntelligenceJobRun) -> None:
        if run.evidence.request.trigger_type == "user_request" and not run.candidates.eligible_coach_audit_payloads:
            # Keep the model input candidate-free: this is an explicit request,
            # not a host-detected lexical event. The audit envelope still
            # records which bounded evidence scope and physical track the
            # request was evaluated against.
            audit_paragraph = (
                run.evidence.request.context_paragraphs[-1]
                if run.evidence.request.context_paragraphs
                else run.evidence.request.retrieval_paragraphs[-1]
                if run.evidence.request.retrieval_paragraphs
                else None
            )
            if audit_paragraph is not None:
                run.candidates.eligible_coach_audit_payloads = [
                    {
                        "trigger_type": "user_request",
                        "request_scope": "current_context",
                        "candidate_key": f"user-request:{run.evidence.meeting_id}:{run.evidence.job_id}",
                        "evidence_segment_ids": [audit_paragraph.id],
                        "episode_source_track": audit_paragraph.source_track,
                        "episode_speaker": audit_paragraph.speaker,
                        "episode_id": f"user-request:{run.evidence.meeting_id}:{run.evidence.job_id}",
                        "candidate_priority": 0,
                    }
                ]
        if run.candidates.lifecycle_refresh:
            # Keep lifecycle metadata on the host-side audit envelope.  The
            # bridge validates and intentionally strips unknown candidate
            # fields before sending them to the model.
            for candidate_payload in run.candidates.eligible_coach_candidate_payloads:
                candidate_payload["lifecycle_refresh"] = True
                candidate_payload["lifecycle_previous_decision_id"] = str(
                    (run.candidates.lifecycle_previous_decision or {}).get("decision_id") or ""
                )

    def _ij_sample_provider_budget(self, run: IntelligenceJobRun) -> None:
        # Explicit user requests are already a coaching decision. They must
        # enter the requested Pi lane even when there is no fresh lexical
        # candidate; the normal delta path remains candidate-gated.
        run.candidates.coach_would_trigger = run.candidates.coach_gate_open and (
            run.policy.coach_runtime_requested != "pi"
            or bool(run.candidates.coach_candidates)
            or run.evidence.request.trigger_type in {"user_request", "task_due", "answer_ready", "discussion_update"}
        )
        run.candidates.coach_evaluation_started_at_ms = time.time_ns() // 1_000_000
        (
            run.candidates.job_budget_remaining_at_coach_start_ms,
            run.candidates.hard_coach_provider_timeout_ms,
        ) = _realtime_coach_budget_ms(
            deadline_at_ms=run.provider.job_deadline_at_ms,
            now_ms=run.candidates.coach_evaluation_started_at_ms,
            configured_timeout_seconds=min(run.provider.config.timeout_seconds, 25.0),
        )
        (
            run.candidates.soft_budget_remaining_at_coach_start_ms,
            run.candidates.soft_provider_budget_ms,
        ) = _realtime_coach_soft_budget_ms(
            soft_deadline_at_ms=run.provider.soft_deadline_at_ms,
            now_ms=run.candidates.coach_evaluation_started_at_ms,
        )
        # A Pi turn must fit both contracts: the existing hard job deadline
        # and the shorter product usefulness window.  Keep the old hard
        # budget untouched for semantic/direct paths, while constraining every
        # Pi invocation (including a direct fallback) to this effective cap.
        run.candidates.coach_provider_timeout_ms = (
            min(run.candidates.hard_coach_provider_timeout_ms, run.candidates.soft_provider_budget_ms)
            if run.provider.soft_deadline_at_ms is not None
            else run.candidates.hard_coach_provider_timeout_ms
        )
        run.candidates.hard_budget_exhausted = bool(
            run.candidates.coach_would_trigger
            and run.policy.coach_runtime_requested == "pi"
            and run.candidates.hard_coach_provider_timeout_ms < REALTIME_COACH_MIN_PROVIDER_BUDGET_MS
        )
        run.candidates.soft_budget_exhausted = bool(
            run.candidates.coach_would_trigger
            and run.policy.coach_runtime_requested == "pi"
            and run.provider.soft_deadline_at_ms is not None
            and run.candidates.soft_provider_budget_ms < REALTIME_COACH_MIN_PROVIDER_BUDGET_MS
        )
        run.candidates.correction_lane_active_at_coach_start = self.llm_lane_locks.is_active(
            run.evidence.meeting_id,
            "correction",
        )

    def _ij_admit_provider_circuit(self, run: IntelligenceJobRun) -> None:
        run.admission.provider_access_scope = (
            "pi_deep"
            if (
                run.candidates.coach_would_trigger
                and run.policy.coach_runtime_requested == "pi"
                and run.policy.coach_priority_mode == "deep"
            )
            else "pi_realtime"
            if run.candidates.coach_would_trigger and run.policy.coach_runtime_requested == "pi"
            else "direct_semantic"
        )
        run.admission.realtime_circuit_identity = _realtime_provider_identity(
            run.provider.config,
            scope=run.admission.provider_access_scope,
        )
        run.admission.provider_circuit = self.realtime_provider_circuits[run.admission.provider_access_scope]
        run.admission.coach_circuit_admission = None
        run.admission.coach_circuit_permit = None
        run.admission.coach_circuit_suppressed = False
        run.admission.coach_circuit_reason: str | None = None
        run.admission.coach_reservation: dict[str, Any] | None = None
        run.admission.coach_reservation_audit: dict[str, Any] = {}
        run.admission.coach_reservation_suppressed = False
        run.admission.coach_reservation_reason: str | None = None
        run.admission.coach_reservation_conflict: dict[str, Any] | None = None
        if run.admission.provider_access_scope == "direct_semantic":
            run.admission.coach_circuit_admission = _acquire_direct_semantic_provider_admission(
                run.admission.provider_circuit,
                run.admission.realtime_circuit_identity,
            )
        elif run.candidates.hard_coach_provider_timeout_ms >= REALTIME_COACH_MIN_PROVIDER_BUDGET_MS:
            # Admit a bounded Pi recovery trial using the hard budget even when
            # the soft window has already closed. This preserves the specific
            # circuit reason without starting Provider work after the cutoff.
            run.admission.coach_circuit_admission = run.admission.provider_circuit.acquire(
                run.admission.realtime_circuit_identity
            )
        if run.admission.coach_circuit_admission is not None:
            if run.admission.coach_circuit_admission.admitted:
                run.admission.coach_circuit_permit = run.admission.coach_circuit_admission.permit
            else:
                run.admission.coach_circuit_suppressed = True
                run.admission.coach_circuit_reason = str(run.admission.coach_circuit_admission.snapshot.reason)

    def _ij_select_coach_lane(self, run: IntelligenceJobRun) -> None:
        run.admission.coach_budget_exhausted = (
            run.candidates.hard_budget_exhausted or run.candidates.soft_budget_exhausted
        )
        run.admission.coach_triggered = (
            run.candidates.coach_would_trigger
            and not run.admission.coach_budget_exhausted
            and not run.admission.coach_circuit_suppressed
        )
        if (
            run.admission.coach_circuit_permit is not None
            and run.admission.provider_access_scope in {"pi_realtime", "pi_deep"}
            and not run.admission.coach_triggered
        ):
            # Admission happens before the soft-window decision so an open
            # circuit can still report its more useful suppression reason.
            # When that decision leaves no viable Pi budget, however, no
            # Provider attempt owns this permit. Releasing it is essential for
            # half-open circuits: otherwise their single probe remains marked
            # in-flight indefinitely and every later caller is suppressed.
            run.admission.coach_circuit_permit.release()
            run.admission.coach_circuit_permit = None

    def _ij_trace_candidate_admission(self, run: IntelligenceJobRun) -> None:
        candidate_outcome = (
            "disabled"
            if not run.policy.coach_enabled
            else "lifecycle_refresh"
            if run.candidates.lifecycle_refresh
            else "cooldown_suppressed"
            if run.candidates.cooldown_suppressed_candidate_keys
            else "eligible"
            if run.candidates.detected_coach_candidates
            else "none"
        )
        run.admission.circuit_outcome = (
            "not_checked"
            if run.admission.coach_circuit_admission is None
            else "admitted"
            if run.admission.coach_circuit_admission.admitted
            else "denied"
        )
        try:
            self.pipeline_traces.record_route(
                run.evidence.job_id,
                "pi_coach"
                if run.candidates.coach_would_trigger and run.policy.coach_runtime_requested == "pi"
                else "direct_coach"
                if run.candidates.coach_would_trigger
                else "direct_semantic",
                candidate_outcome=candidate_outcome,
                circuit_outcome=run.admission.circuit_outcome,
                monotonic_ns=time.monotonic_ns(),
            )
        except ValueError:
            # A durable retry reuses the same trace and may reach a different
            # admission result. Preserve the first route decision rather than
            # letting a diagnostic-only update fail product execution.
            pass
