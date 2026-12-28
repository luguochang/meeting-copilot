from __future__ import annotations

import time
from typing import Any

from meeting_copilot_web_mvp.automatic_coach_policy import (
    automatic_deep_coach_admission,
    automatic_intelligence_admission,
    automatic_task_due_admission,
)
from meeting_copilot_web_mvp.pi_coach_runtime import configured_coach_runtime
from meeting_copilot_web_mvp.realtime_answer_copilot import detect_answer_trigger
from meeting_copilot_web_mvp.realtime_intelligence import (
    RealtimeIntelligenceResponse,
    build_realtime_coach_provenance_decision,
    realtime_coach_candidate_events,
)
from meeting_copilot_web_mvp.v2_persistence import IntelligenceEvidenceSuperseded

from .coach_candidates import _latest_active_pi_coach_intervention
from .coach_lifecycle import _pi_lifecycle_resolution_signal
from .intelligence_job_state import IntelligenceJobRun


class IntelligencePolicyMixin:
    def _ij_resolve_due_closure(self, run: IntelligenceJobRun) -> dict[str, Any]:
        run.policy.now_ms = time.time_ns() // 1_000_000
        previous_id = str(run.evidence.due_source["decision"]["decision_id"])
        closure = build_realtime_coach_provenance_decision(
            request=run.evidence.request, origin="pi", status="protected_silent",
            status_reason="resolved_by_fresh_evidence",
            decision_reason="本次新增证据已回应原提醒，已关闭该提醒。",
        )
        closure.update({"job_id": run.evidence.job_id, "lifecycle_refresh": True,
                        "lifecycle_refresh_previous_decision_id": previous_id,
                        "lifecycle_refresh_evidence_segment_ids": [p.id for p in run.policy.closure_request.new_paragraphs],
                        "lifecycle_refresh_evidence_quote": "\n".join(p.text for p in run.policy.closure_request.new_paragraphs)[:2000],
                        "lifecycle_action": "deprioritize", "llm_called": False,
                        "llm_call_status": "not_called", "runtime_requested": "pi", "runtime_used": None,
                        "pi_provider_attempted": False, "completed_at_ms": run.policy.now_ms})
        if self._automatic_due_source_context(run.evidence.meeting_id, previous_id,
                target_seq=int(run.job.get("input_transcript_seq") or 0)) != run.evidence.due_source:
            raise IntelligenceEvidenceSuperseded("due coach source changed before closure")
        run.policy.applied = self.v2_persistence.apply_intelligence_response(
            meeting_id=run.evidence.meeting_id, job_id=run.evidence.job_id,
            response={**RealtimeIntelligenceResponse((), None, (), None).to_dict(),
                      "coach_decision": closure, "coach_intervention": None,
                      "source_evidence": run.evidence.due_source["document_sources"], "input_context": run.evidence.input_binding},
            now_ms=run.policy.now_ms,
        )
        return {"schema_version": "v2_realtime_intelligence_job_output.v1", "applied": run.policy.applied,
                "formal_event_context": None, "transport_mode": "local_lifecycle_resolution",
                "provider_attempt_count": 0, "coach": {"triggered": False,
                    "status": "protected_silent", "decision": run.policy.applied.get("coach_decision"),
                    "pi_provider_attempted": False, "intervention": None}}

    def _ij_admit_due_request(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        if run.evidence.trigger_type == "task_due":
            assert run.evidence.due_source is not None
            run.policy.closure_request = (
                self._due_closure_request(run.evidence.meeting_id, run.evidence.due_source)
                if run.evidence.due_source["fresh_segments"]
                else None
            )
            is_closure = run.policy.closure_request is not None and _pi_lifecycle_resolution_signal(
                run.policy.closure_request,
                run.evidence.due_source["intervention"],
            )
            prior_due_jobs = self._due_scoped_prior_jobs(
                run.evidence.due_source,
                self.v2_persistence.list_jobs(meeting_id=run.evidence.meeting_id, lane="intelligence"),
            )
            already_checked = any(
                prior.get("trigger_type") == "task_due"
                and str(prior.get("id") or "") != run.evidence.job_id
                and str(prior.get("work_item_id") or "") == str(run.job.get("work_item_id") or "")
                and int(prior.get("input_transcript_seq") or 0) >= run.evidence.due_source["input_transcript_seq"]
                for prior in prior_due_jobs
            )
            if is_closure and not already_checked:
                # Closure is a host state transition over fresh, source-valid
                # facts. It neither buys a model turn nor creates a new card.
                return self._ij_resolve_due_closure(run)
            due_admission = automatic_task_due_admission(
                policy=run.policy.proactive_policy,
                meeting_goal=run.evidence.preparation.meeting_goal if run.evidence.preparation is not None else None,
                has_selected_evidence=bool(run.evidence.document_evidence or run.evidence.project_context.get("items")),
                source_valid=True,
                has_new_evidence=bool(run.evidence.due_source["fresh_segments"]),
                decision_id=str(run.job.get("work_item_id") or ""),
                input_transcript_seq=run.evidence.due_source["input_transcript_seq"],
                prior_jobs=prior_due_jobs,
                now_ms=time.time_ns() // 1_000_000,
                current_job_id=run.evidence.job_id,
            )
            if not due_admission.allowed or not run.policy.coach_enabled:
                return {
                    "schema_version": "v2_realtime_intelligence_job_output.v1",
                    "applied": False,
                    "formal_event_context": None,
                    "transport_mode": "automatic_coach_policy_suppressed",
                    "provider_attempt_count": 0,
                    "coach": {
                        "triggered": False,
                        "status": "suppressed",
                        "suppression_reason": due_admission.reason
                        if not due_admission.allowed
                        else "disabled_by_setting",
                        "pi_provider_attempted": False,
                        "intervention": None,
                    },
                }
        return None

    def _ij_admit_ready_answer(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        if run.evidence.trigger_type == "answer_ready":
            expansion = automatic_deep_coach_admission(
                policy=run.policy.proactive_policy,
                meeting_goal=run.evidence.preparation.meeting_goal if run.evidence.preparation is not None else None,
                has_selected_evidence=bool(run.evidence.document_evidence or run.evidence.project_context.get("items")),
                prior_jobs=self.v2_persistence.list_jobs(meeting_id=run.evidence.meeting_id, lane="intelligence"),
                now_ms=time.time_ns() // 1_000_000,
                current_job_id=run.evidence.job_id,
            )
            if not expansion.allowed or not run.policy.coach_enabled:
                return {
                    "schema_version": "v2_realtime_intelligence_job_output.v1",
                    "applied": False,
                    "formal_event_context": None,
                    "transport_mode": "automatic_coach_policy_suppressed",
                    "provider_attempt_count": 0,
                    "coach": {
                        "enabled": run.policy.coach_enabled,
                        "triggered": False,
                        "status": "suppressed",
                        "suppression_reason": expansion.reason if run.policy.coach_enabled else "disabled_by_setting",
                        "runtime_requested": configured_coach_runtime(),
                        "runtime_used": None,
                        "pi_provider_attempted": False,
                        "intervention": None,
                    },
                    "semantic": {"status": "fast_answer_already_completed", "error_class": None},
                }
        return None

    def _ij_defer_to_answer(self, run: IntelligenceJobRun) -> dict[str, Any]:
        self._mark_v2_job_stage(
            run.job,
            "validated",
            attributes={
                "revision_count": 0,
                "state_change_count": 0,
                "suppression_reason": "fast_answer_owns_question",
                "answer_job_id": str(run.policy.answer_job.get("id") or ""),
            },
        )
        return {
            "schema_version": "v2_realtime_intelligence_job_output.v1",
            "applied": False,
            "formal_event_context": None,
            "transport_mode": "fast_answer_lane_owned",
            "ttft_ms": None,
            "repair_ttft_ms": None,
            "provider_attempt_count": 0,
            "repair_attempted": False,
            "usage": None,
            "model": None,
            "coach": {
                "enabled": run.policy.coach_enabled,
                "triggered": False,
                "status": "suppressed",
                "suppression_reason": "fast_answer_owns_question",
                "runtime_requested": run.policy.coach_runtime_requested,
                "runtime_used": None,
                "pi_provider_attempted": False,
                "intervention": None,
            },
            "semantic": {
                "status": "suppressed_by_answer_lane",
                "error_class": None,
            },
        }

    def _ij_admit_delta_answer(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        if run.evidence.trigger_type in {"delta", "transcript_delta"}:
            run.policy.answer_job = next(
                (
                    candidate
                    for candidate in self.v2_persistence.list_jobs(
                        meeting_id=run.evidence.meeting_id,
                        lane="answer",
                    )
                    if str(candidate.get("evidence_segment_id") or "") == run.evidence.target_id
                ),
                None,
            )
            answer_trigger = detect_answer_trigger(
                text=run.evidence.target.get("normalized_text") or run.evidence.target.get("text"),
                source_track=run.evidence.target.get("source_track"),
                preset_id=(run.evidence.preparation.preset_id if run.evidence.preparation is not None else "general"),
                allow_single_track_microphone=bool(
                    run.evidence.preparation is not None
                    and run.evidence.preparation.input_source == "microphone"
                    and run.evidence.target.get("source_track") == "microphone"
                ),
                single_track_focus_terms=(
                    (*run.evidence.preparation.focus_points, *run.evidence.preparation.hotwords)
                    if run.evidence.preparation is not None
                    else ()
                ),
            )
            if run.policy.answer_job is not None and answer_trigger.should_answer:
                return self._ij_defer_to_answer(run)
        return None

    def _ij_admit_background_work(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        if run.evidence.trigger_type in {"delta", "transcript_delta"}:
            # Closing an existing card must not wait for the background model
            # cadence. The bounded resolution matcher is also used below when
            # the provider lane records the superseding silent decision.
            resolving_active_card = False
            if run.policy.coach_enabled and run.policy.coach_runtime_requested == "pi":
                active_card = _latest_active_pi_coach_intervention(
                    self.v2_persistence,
                    run.evidence.meeting_id,
                    now_ms=time.time_ns() // 1_000_000,
                )
                resolving_active_card = bool(
                    active_card is not None and _pi_lifecycle_resolution_signal(run.evidence.request, active_card[1])
                )
            background_admission = automatic_intelligence_admission(
                policy=run.policy.proactive_policy,
                prior_jobs=self.v2_persistence.list_jobs(meeting_id=run.evidence.meeting_id, lane="intelligence"),
                now_ms=time.time_ns() // 1_000_000,
                current_job_id=run.evidence.job_id,
                has_new_evidence=bool(run.evidence.request.new_paragraphs),
                urgent=resolving_active_card
                or any(
                    candidate.event_type in {"commitment_without_condition", "missing_next_step"}
                    for candidate in realtime_coach_candidate_events(run.evidence.request)
                ),
            )
            if not background_admission.allowed:
                return {
                    "schema_version": "v2_realtime_intelligence_job_output.v1",
                    "applied": False,
                    "formal_event_context": None,
                    "transport_mode": "automatic_coach_policy_suppressed",
                    "provider_attempt_count": 0,
                    "coach": {
                        "enabled": run.policy.coach_enabled,
                        "triggered": False,
                        "status": "suppressed",
                        "suppression_reason": background_admission.reason,
                        "runtime_requested": run.policy.coach_runtime_requested,
                        "runtime_used": None,
                        "pi_provider_attempted": False,
                        "intervention": None,
                    },
                    "semantic": {"status": "deferred_by_low_frequency_policy", "error_class": None},
                }
        return None
