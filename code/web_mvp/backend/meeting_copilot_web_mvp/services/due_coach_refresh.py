from __future__ import annotations

import asyncio
import os
import sqlite3
import time

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.automatic_coach_policy import (
    automatic_discussion_admission,
    automatic_task_due_admission,
    discussion_understanding_ready,
)
from meeting_copilot_web_mvp.knowledge_context import retrieve_meeting_knowledge

from .app_constants import _log
from .coach_follow_up import _coach_due_work_items
from .coach_lifecycle import _pi_lifecycle_resolution_signal
from .export_download import _v2_complete_transcript


class _DueCoachRefresh:
    enqueued: int


class DueCoachRefreshMixin:
    async def _refresh_due_coach_items(self) -> int:
        """Enqueue due Pi follow-ups; the handler handles no-new-evidence locally."""
        if self.v2_persistence is None or self.v2_executor is None:
            return 0
        if self.v2_persistence.semantic_projection_mode != "llm_first":
            return 0
        if self.copilot_v2.running or not self._realtime_coach_enabled():
            return 0
        try:
            provider_configured = llm_service.LlmConfig.from_env() is not None
        except (TypeError, ValueError):
            provider_configured = False
        if not provider_configured:
            return 0
        now_ms = time.time_ns() // 1_000_000
        try:
            live_page = await asyncio.to_thread(
                self.v2_persistence.list_meetings_page,
                status="live",
                limit=100,
            )
        except (OSError, sqlite3.Error, TypeError, ValueError):
            return 0
        progress = _DueCoachRefresh()
        progress.enqueued = 0
        for meeting in live_page.get("meetings") or []:
            meeting_id = str(meeting.get("id") or "").strip()
            if not meeting_id:
                continue
            try:
                # Use the same bounded pagination and formal-event filtering as
                # the meeting snapshot. ``list_events`` rejects pages above
                # MAX_EVENT_PAGE_LIMIT, so asking it for an oversized page
                # made every production scheduler tick fail before it could
                # inspect a due work item.
                events, due_items, segments, preparation, policy, state_enabled, participation_profile = await self._due_meeting_context(meeting_id, now_ms)
                automatic_job, direct_participation = await self._enqueue_automatic_discussion(participation_profile, meeting_id, policy, now_ms, progress)
                # Memory catches up during a pause; it is not Pi's admission gate.
                await self._enqueue_automatic_discussion_state(
                    state_enabled, participation_profile, automatic_job, meeting_id, direct_participation,
                    now_ms, progress,
                )
                await self._enqueue_due_work_item_jobs(
                    meeting_id, due_items, events, segments, policy, preparation, now_ms, progress,
                )
            except (OSError, sqlite3.Error, TypeError, ValueError, KeyError) as exc:
                _log.warning(
                    "meeting.coach_due_refresh.scan_failed",
                    meeting_id=meeting_id,
                    error_class=type(exc).__name__,
                )
        if progress.enqueued:
            self.v2_executor.wake("intelligence")
        return progress.enqueued

    async def _due_meeting_context(self, meeting_id, now_ms):
        events = await asyncio.to_thread(self._all_v2_formal_events, meeting_id)
        durable_items = await asyncio.to_thread(
            self.v2_persistence.list_agent_work_items,
            meeting_id,
            state="ready",
            limit=24,
        )
        due_items = _coach_due_work_items(
            events,
            now_ms=now_ms,
            durable_items=durable_items,
        )
        segments = _v2_complete_transcript(self.v2_persistence, meeting_id) if due_items else []
        preparation = (
            self.meeting_preparation_store.get(meeting_id) if self.meeting_preparation_store is not None else None
        )
        policy = (
            preparation.proactive_suggestion_policy
            if preparation is not None
            else self.v2_persistence.get_coach_input_context(meeting_id)["user_memory"]["preferences"].get(
                "suggestion_policy", "low_frequency"
            )
        )
        state_enabled = str(os.environ.get("MEETING_COPILOT_DISCUSSION_STATE_ENABLED", "1")).strip().lower() in {
            "1",
            "true",
            "on",
            "yes",
        }
        participation_profile = self._live_analysis_profile(meeting_id) == "participation"
        if participation_profile:
            due_items = []
        return events, due_items, segments, preparation, policy, state_enabled, participation_profile

    async def _enqueue_automatic_discussion(self, participation_profile, meeting_id, policy, now_ms, progress):
        automatic_job = None
        direct_participation = str(os.environ.get("MEETING_COPILOT_DISCUSSION_DIRECT_ENABLED", "1")).strip().lower() in {"1", "true", "on", "yes"}
        automatic_discussion_enabled = str(os.environ.get("MEETING_COPILOT_DISCUSSION_AUTOMATIC_ENABLED", "1")).strip().lower() in {"1", "true", "on", "yes"}
        if automatic_discussion_enabled and participation_profile and not (self.provider_lane_registry.active_realtime_count or self.provider_lane_registry.pending_realtime_count):
            discussion = self.v2_persistence.get_current_discussion(meeting_id)
            discussion_jobs = self.v2_persistence.list_jobs(meeting_id=meeting_id, lane="intelligence")
            correction_jobs = self.v2_persistence.list_jobs(meeting_id=meeting_id, lane="correction")
            if direct_participation or discussion_understanding_ready(discussion, [*discussion_jobs, *correction_jobs]):
                admission = automatic_discussion_admission(policy=policy,
                    prior_jobs=[job for job in discussion_jobs
                                if (job.get("request_context") or {}).get("task_mode") != "discussion_state"], now_ms=now_ms,
                    revised_recovery_job_ids=self.v2_persistence.discussion_revised_recovery_job_ids(meeting_id))
                if admission.allowed:
                    query = str((discussion or {}).get("context", {}).get("current_problem") or "")[:200]
                    if direct_participation:
                        recent = self.v2_persistence.get_snapshot(meeting_id, segment_limit=3)["segments"]
                        query = " ".join(str(item.get("normalized_text") or item.get("text") or "") for item in recent)[-200:]
                    evidence = retrieve_meeting_knowledge(self.knowledge_repository, meeting_id, query, include_attachments=True, prefer_complete_attachments=True, include_fallback=False) if self.knowledge_repository is not None else []
                    enqueue = (self.v2_persistence.enqueue_realtime_participation if direct_participation
                               else self.v2_persistence.enqueue_discussion_update)
                    automatic_job = await asyncio.to_thread(enqueue,
                        meeting_id=meeting_id, now_ms=now_ms, source_evidence=evidence)
                    if automatic_job is not None:
                        for preempted_id in automatic_job["request_context"].get("preempted_job_ids") or []:
                            self.v2_executor.supersede_running("discussion_state", meeting_id=meeting_id,
                                replacement_job_id=automatic_job["id"], expected_job_id=preempted_id)
                        progress.enqueued += 1
        return automatic_job, direct_participation

    async def _enqueue_automatic_discussion_state(
        self,
        state_enabled,
        participation_profile,
        automatic_job,
        meeting_id,
        direct_participation,
        now_ms,
        progress,
    ):
        if state_enabled and participation_profile and automatic_job is None:
            state_job = None
            live_pi = any(
                job.get("status") in {"pending", "running", "retry_wait"}
                and (job.get("request_context") or {}).get("task_mode") != "discussion_state"
                for job in self.v2_persistence.list_jobs(meeting_id=meeting_id, lane="intelligence")
            )
            if not direct_participation or not live_pi:
                state_job = await asyncio.to_thread(
                    self.v2_persistence.enqueue_discussion_state,
                    meeting_id=meeting_id,
                    now_ms=now_ms,
                    **({"stable_ms": 15_000} if direct_participation else {}),
                )
            if state_job is not None:
                self.v2_executor.wake("discussion_state")
                progress.enqueued += 1

    async def _enqueue_due_work_item_jobs(
        self,
        meeting_id,
        due_items,
        events,
        segments,
        policy,
        preparation,
        now_ms,
        progress,
    ):
        project_outcomes = getattr(self.app.state, "project_outcomes", None)
        project_context = project_outcomes.context_for_meeting(meeting_id) if project_outcomes is not None else {}
        meeting_jobs = self.v2_persistence.list_jobs(meeting_id=meeting_id, lane="intelligence") if due_items else []
        for item in due_items:
            decision_id = str(item.get("item_id") or "").strip()
            if not decision_id:
                continue
            source = self._automatic_due_source_context(meeting_id, decision_id, events=events, segments=segments)
            if source is None:
                continue
            prior_jobs = self._due_scoped_prior_jobs(source, meeting_jobs)
            already_checked = any(
                prior.get("trigger_type") == "task_due"
                and str(prior.get("work_item_id") or "") == decision_id
                and int(prior.get("input_transcript_seq") or 0) >= source["input_transcript_seq"]
                for prior in prior_jobs
            )
            if already_checked:
                continue
            closure = bool(source["fresh_segments"]) and _pi_lifecycle_resolution_signal(
                self._due_closure_request(meeting_id, source),
                source["intervention"],
            )
            admission = automatic_task_due_admission(
                policy=policy,
                meeting_goal=preparation.meeting_goal if preparation is not None else None,
                has_selected_evidence=bool(source["document_sources"] or project_context.get("items")),
                source_valid=True,
                has_new_evidence=bool(source["fresh_segments"]),
                decision_id=decision_id,
                input_transcript_seq=source["input_transcript_seq"],
                prior_jobs=prior_jobs,
                now_ms=now_ms,
            )
            if not closure and not admission.allowed:
                continue
            job = await asyncio.to_thread(
                self.v2_persistence.enqueue_due_coach_refresh,
                meeting_id=meeting_id,
                decision_id=decision_id,
                now_ms=now_ms,
            )
            if job is not None:
                progress.enqueued += 1
                meeting_jobs.append(job)
