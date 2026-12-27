from __future__ import annotations

import asyncio
import sqlite3
import time
from dataclasses import replace
from typing import Any

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.automatic_coach_policy import automatic_deep_coach_admission
from meeting_copilot_web_mvp.knowledge_context import retrieve_meeting_knowledge
from meeting_copilot_web_mvp.pipeline_trace import observe_provider_timing
from meeting_copilot_web_mvp.realtime_answer_copilot import (
    automatic_answer_policy_gate,
    build_realtime_answer_messages,
    detect_answer_trigger,
    ground_realtime_answer,
)
from meeting_copilot_web_mvp.streaming_llm_provider import OpenAICompatibleStreamingProvider
from meeting_copilot_web_mvp.v2_persistence import StaleEvidenceError
from meeting_copilot_web_mvp.v2_streaming_suggestions import generate_streaming_suggestion

from .correction_audit import ProviderRuntimeNotConfiguredDeferred
from .derivation_policy import _ensure_llm_provider_allowed_for_derivation


class DurableAnswerJobsMixin:
    async def _default_v2_answer_job_handler(self, job: dict[str, Any]) -> dict[str, Any]:
        """Generate the immediate speakable answer independently from Pi."""

        if self.v2_persistence is None:
            raise RuntimeError("V2 persistence is unavailable")
        if str(job.get("kind") or "") != "answer":
            raise ValueError("answer handler requires an answer job")
        session_id = str(job["meeting_id"])
        if self._profile_disables_automatic_job(job):
            return self._profile_disabled_job_result()
        segment, preparation, trigger, proactive_policy = self._select_durable_answer_trigger(session_id, job)
        if not trigger.should_answer or not trigger.question_text:
            return {
                "generated_answer_count": 0,
                "reason": trigger.reason,
                "confidence": trigger.confidence,
            }

        answer_id, lease_owner = self._start_durable_answer_draft(job, session_id, trigger)

        config = self._durable_answer_config(answer_id, job, lease_owner, session_id)
        lane_lease = self.llm_lane_locks.try_acquire(session_id, "answer")
        if lane_lease is None:
            raise RuntimeError("answer lane is already in flight")
        try:
            return await self._generate_grounded_durable_answer(
                answer_id,
                job,
                lease_owner,
                session_id,
                preparation,
                trigger,
                segment,
                config,
                proactive_policy,
            )
        finally:
            lane_lease.release()

    def _select_durable_answer_trigger(self, session_id, job):
        segment = self.v2_persistence.get_transcript_segment(
            session_id,
            str(job["evidence_segment_id"]),
        )
        preparation = (
            self.meeting_preparation_store.get(session_id) if self.meeting_preparation_store is not None else None
        )
        trigger = detect_answer_trigger(
            text=segment.get("normalized_text") or segment.get("text"),
            source_track=segment.get("source_track"),
            preset_id=preparation.preset_id if preparation is not None else "general",
            allow_single_track_microphone=bool(
                preparation is not None
                and preparation.input_source == "microphone"
                and segment.get("source_track") == "microphone"
            ),
            single_track_focus_terms=(
                (*preparation.focus_points, *preparation.hotwords) if preparation is not None else ()
            ),
        )
        if job.get("trigger_type") in {"discussion", "transcript_revision_discussion"}:
            trigger = replace(
                trigger,
                should_answer=True,
                question_text="当前讨论重点",
                reason="discussion",
                confidence=0.85,
            )
        proactive_policy = (
            preparation.proactive_suggestion_policy
            if preparation is not None
            else self.v2_persistence.get_coach_input_context(session_id)["user_memory"]["preferences"].get(
                "suggestion_policy", "low_frequency"
            )
        )
        trigger = automatic_answer_policy_gate(
            trigger,
            proactive_policy=proactive_policy,
            meeting_goal=preparation.meeting_goal if preparation is not None else None,
        )
        return segment, preparation, trigger, proactive_policy

    def _start_durable_answer_draft(self, job, session_id, trigger):
        answer_id = f"answer:{job['id']}"
        lease_owner = str(job.get("lease_owner") or "")
        self.v2_persistence.upsert_suggestion_draft(
            suggestion_id=answer_id,
            meeting_id=session_id,
            job_id=str(job["id"]),
            generation_id=str(job["generation_id"]),
            evidence_segment_id=str(job["evidence_segment_id"]),
            evidence_transcript_seq=int(job["input_transcript_seq"]),
            evidence_hash=str(job["evidence_hash"]),
            state_revision=int(job["input_version"]),
            draft_text="",
            draft_seq=0,
            now_ms=time.time_ns() // 1_000_000,
            kind="answer",
            question_text=trigger.question_text,
            runtime="openai_compatible_streaming",
            lease_owner=lease_owner or None,
        )
        return answer_id, lease_owner

    def _durable_answer_config(self, answer_id, job, lease_owner, session_id):
        config = llm_service.LlmConfig.from_env()
        if config is None:
            self.v2_persistence.update_suggestion_error(
                suggestion_id=answer_id,
                error_class="provider_not_configured",
                now_ms=time.time_ns() // 1_000_000,
                expected_job_id=str(job["id"]),
                expected_lease_owner=lease_owner,
            )
            raise ProviderRuntimeNotConfiguredDeferred()
        config = llm_service.realtime_config(config)
        _ensure_llm_provider_allowed_for_derivation(
            config,
            allow_non_acceptance_execution=False,
        )
        self._enforce_llm_budget(session_id, purpose="realtime_answer", config=config)
        return config

    async def _bind_durable_answer_evidence(self, session_id, preparation, answer_id, job, lease_owner, trigger):
        project_outcomes = getattr(self.app.state, "project_outcomes", None)
        project_context = (
            await asyncio.to_thread(project_outcomes.context_for_meeting, session_id)
            if project_outcomes is not None
            else {}
        )
        input_snapshot = self.v2_persistence.get_coach_input_context(
            session_id, preparation.preset_id if preparation is not None else "general"
        )
        input_binding = input_snapshot["input_context"]
        if project_context.get("project_id") and (
            project_context["project_id"] != input_binding["project_id"]
            or project_context["project_revision"] != input_binding["project_revision"]
        ):
            raise StaleEvidenceError("project state changed while preparing answer context")
        bound_answer = self.v2_persistence.bind_answer_context_evidence(
            suggestion_id=answer_id,
            now_ms=time.time_ns() // 1_000_000,
            expected_job_id=str(job["id"]),
            expected_lease_owner=lease_owner,
            supersedes_suggestion_id=(
                str(job.get("work_item_id") or "") or None
                if str(job.get("trigger_type") or "").startswith("transcript_revision")
                else None
            ),
            source_evidence=(
                retrieve_meeting_knowledge(
                    self.knowledge_repository,
                    session_id,
                    trigger.question_text,
                    memory_scene=preparation.preset_id if preparation is not None else "general",
                    include_attachments=True,
                )
                if self.knowledge_repository is not None
                else ()
            ),
            input_context=input_binding,
        )
        context_segments = bound_answer["context_segments"]
        return project_context, input_binding, bound_answer, context_segments

    def _prepare_durable_answer_messages(
        self,
        trigger,
        context_segments,
        bound_answer,
        project_context,
        preparation,
        segment,
    ):
        messages = build_realtime_answer_messages(
            response_mode="discussion" if trigger.reason == "discussion" else "question",
            question_text=trigger.question_text,
            context_segments=context_segments,
            document_evidence=bound_answer["source_evidence"],
            project_context=project_context,
            user_memory=bound_answer["user_memory"],
            preset_id=preparation.preset_id if preparation is not None else "general",
            meeting_goal=preparation.meeting_goal if preparation is not None else None,
            participant_role=preparation.participant_role if preparation is not None else None,
            focus_points=preparation.focus_points if preparation is not None else (),
            single_track_mixed=bool(
                preparation is not None
                and preparation.input_source == "microphone"
                and segment.get("source_track") == "microphone"
            ),
        )
        grounding_audit: dict[str, Any] = {}

        def ground_answer(final_text: str) -> str:
            grounded = ground_realtime_answer(
                final_text,
                evidence_texts=[item.get("normalized_text") or item.get("text") or "" for item in context_segments]
                + [item["quote"] for item in bound_answer["source_evidence"]]
                + [
                    str(item.get(key) or "")
                    for item in project_context.get("items", [])
                    for key in ("text", "owner", "due")
                ],
            )
            grounding_audit["removed_claim_types"] = list(grounded.removed_claim_types)
            return grounded.text

        return messages, grounding_audit, ground_answer

    async def _stream_durable_answer(self, config, job, messages, answer_id, trigger, ground_answer, lease_owner):
        streaming_client = self._provider_client_for_lane("answer")
        if streaming_client is None:
            raise RuntimeError("answer streaming LLM client is not started")
        audit = llm_service.provider_audit_metadata(config, purpose="realtime_answer")
        provider = OpenAICompatibleStreamingProvider(
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
            client=streaming_client,
            timeout_seconds=min(config.timeout_seconds, 12.0),
            api_style=config.api_style,
        )
        try:
            result = await generate_streaming_suggestion(
                job=job,
                messages=messages,
                provider=provider,
                persistence=self.v2_persistence,
                suggestion_id=answer_id,
                question_text=trigger.question_text,
                runtime="openai_compatible_streaming",
                provider_name=str(audit.get("provider") or "openai_compatible"),
                model=str(audit.get("model") or config.model),
                max_characters=420,
                completion_parameters={
                    "reasoning_effort": "low",
                    "temperature": 0.25,
                    "max_completion_tokens": 480,
                },
                final_text_transform=ground_answer,
            )
        except Exception as exc:
            category = getattr(exc, "category", None)
            error_class = str(getattr(category, "value", "") or type(exc).__name__)
            try:
                self.v2_persistence.update_suggestion_error(
                    suggestion_id=answer_id,
                    error_class=error_class,
                    now_ms=time.time_ns() // 1_000_000,
                    expected_job_id=str(job["id"]),
                    expected_lease_owner=lease_owner,
                )
            except (KeyError, ValueError, sqlite3.Error):
                pass
            raise
        return result

    def _record_durable_answer_usage(self, job, session_id, result, config, answer_id):
        observe_provider_timing(
            self.pipeline_traces,
            trace_id=str(job["id"]),
            meeting_id=session_id,
            job_id=str(job["id"]),
            generation_id=str(job.get("generation_id") or "") or None,
            timings=result.get("timings"),
            provider_attempt_count=1,
        )
        self._record_llm_usage(
            session_id,
            purpose="realtime_answer",
            config=config,
            usage=dict(result.get("usage") or {}),
        )
        self._mark_v2_job_stage(job, "validated", attributes={"answer_count": 1})
        self._mark_v2_job_stage(
            job,
            "event_emitted",
            attributes={"suggestion_id": answer_id},
        )

    def _publish_automatic_answer_followup(
        self,
        proactive_policy,
        preparation,
        bound_answer,
        project_context,
        session_id,
        answer_id,
        result,
        trigger,
        grounding_audit,
    ):
        expansion = automatic_deep_coach_admission(
            policy=proactive_policy,
            meeting_goal=preparation.meeting_goal if preparation is not None else None,
            has_selected_evidence=bool(bound_answer["source_evidence"] or project_context.get("items")),
            prior_jobs=self.v2_persistence.list_jobs(meeting_id=session_id, lane="intelligence"),
            now_ms=time.time_ns() // 1_000_000,
        )
        deep_job = (
            self.v2_persistence.enqueue_answer_coach_request(
                meeting_id=session_id,
                answer_id=answer_id,
                now_ms=time.time_ns() // 1_000_000,
            )
            if expansion.allowed
            else None
        )
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.wake()
        return {
            **result,
            "generated_answer_count": 1,
            "trigger_reason": trigger.reason,
            "trigger_confidence": trigger.confidence,
            "grounding_removed_claim_types": grounding_audit.get(
                "removed_claim_types",
                [],
            ),
            "deep_coach_job_id": str(deep_job["id"]) if deep_job is not None else None,
            "deep_coach_admission_reason": expansion.reason,
        }

    async def _generate_grounded_durable_answer(
        self,
        answer_id,
        job,
        lease_owner,
        session_id,
        preparation,
        trigger,
        segment,
        config,
        proactive_policy,
    ):
        self.v2_persistence.update_suggestion_error(
            suggestion_id=answer_id,
            error_class=None,
            now_ms=time.time_ns() // 1_000_000,
            expected_job_id=str(job["id"]),
            expected_lease_owner=lease_owner,
        )
        project_context, input_binding, bound_answer, context_segments = await self._bind_durable_answer_evidence(
            session_id, preparation, answer_id, job, lease_owner, trigger
        )
        messages, grounding_audit, ground_answer = self._prepare_durable_answer_messages(
            trigger,
            context_segments,
            bound_answer,
            project_context,
            preparation,
            segment,
        )

        result = await self._stream_durable_answer(
            config, job, messages, answer_id, trigger, ground_answer, lease_owner
        )
        self._record_durable_answer_usage(job, session_id, result, config, answer_id)
        return self._publish_automatic_answer_followup(
            proactive_policy,
            preparation,
            bound_answer,
            project_context,
            session_id,
            answer_id,
            result,
            trigger,
            grounding_audit,
        )
