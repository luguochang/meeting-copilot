from __future__ import annotations

import asyncio
from typing import Any

from meeting_copilot_web_mvp.knowledge_context import retrieve_meeting_knowledge
from meeting_copilot_web_mvp.realtime_intelligence import MAX_CONTEXT_PARAGRAPHS, MAX_RETRIEVAL_PARAGRAPHS
from meeting_copilot_web_mvp.v2_persistence import IntelligenceEvidenceSuperseded

from .export_download import _v2_complete_transcript
from .intelligence_input import _v2_intelligence_batch_segments, _v2_intelligence_semantic_windows
from .intelligence_job_state import IntelligenceJobRun


class IntelligenceEvidenceMixin:
    def _ij_identify_job(self, run: IntelligenceJobRun) -> None:
        if self.v2_persistence is None:
            raise RuntimeError("V2 persistence is unavailable")
        run.evidence.meeting_id = str(run.job["meeting_id"])
        run.evidence.job_id = str(run.job.get("id") or "").strip()
        run.evidence.request_metadata = dict(run.job.get("request_context") or {})
        run.evidence.participation = run.evidence.request_metadata.get("profile") == "participation"
        if (
            run.evidence.participation
            and self.v2_persistence.discussion_request_state(run.evidence.meeting_id, run.evidence.request_metadata)
            != "valid"
        ):
            raise IntelligenceEvidenceSuperseded("participation discussion changed before execution")
        self.pipeline_traces.create(
            trace_id=run.evidence.job_id,
            meeting_id=run.evidence.meeting_id,
            job_id=run.evidence.job_id,
            generation_id=str(run.job.get("generation_id") or "") or None,
        )
        self._defer_automatic_coach_for_correction(run.job)
        run.evidence.target_id = str(run.job.get("evidence_segment_id") or "")
        run.evidence.trigger_type = str(run.job.get("trigger_type") or "delta").strip()
        if run.evidence.trigger_type not in {
            "delta",
            "transcript_delta",
            "task_due",
            "user_request",
            "answer_ready",
            "discussion_update",
        }:
            raise RuntimeError("intelligence job trigger type is unsupported")

    def _ij_locate_evidence(self, run: IntelligenceJobRun) -> None:
        run.evidence.new_segments, run.evidence.context = _v2_intelligence_batch_segments(self.v2_persistence, run.job)
        run.evidence.participation_retrieval = []
        if run.evidence.participation:
            frozen_ids = {item["segment_id"] for item in run.evidence.request_metadata.get("evidence") or []}
            run.evidence.context = [
                item
                for item in _v2_complete_transcript(self.v2_persistence, run.evidence.meeting_id)
                if item["segment_id"] in frozen_ids
            ]
            run.evidence.participation_retrieval = run.evidence.context[:-MAX_CONTEXT_PARAGRAPHS]
            run.evidence.context = run.evidence.context[-MAX_CONTEXT_PARAGRAPHS:]
            run.evidence.new_segments = []
        run.evidence.target = next(
            (
                segment
                for segment in (*run.evidence.new_segments, *run.evidence.context)
                if str(segment.get("segment_id") or "") == run.evidence.target_id
            ),
            None,
        )
        if run.evidence.target is None:
            run.evidence.target = next(
                (
                    segment
                    for segment in _v2_complete_transcript(self.v2_persistence, run.evidence.meeting_id)
                    if str(segment.get("segment_id") or "") == run.evidence.target_id
                ),
                None,
            )
        if (
            run.evidence.trigger_type in {"delta", "transcript_delta"} and not run.evidence.new_segments
        ) or run.evidence.target is None:
            raise RuntimeError("intelligence evidence segment no longer exists")

    def _ij_validate_evidence(self, run: IntelligenceJobRun) -> None:
        target_transcript_seq = int(run.evidence.target.get("transcript_seq") or 0)
        target_evidence_hash = str(run.evidence.target.get("evidence_hash") or "")
        expected_evidence_hash = str(run.job.get("evidence_hash") or "")
        target_paragraph = next(
            (
                paragraph
                for paragraph in self.v2_persistence.list_semantic_paragraphs(run.evidence.meeting_id).get(
                    "paragraphs", []
                )
                if run.evidence.target_id
                in {str(checkpoint_id) for checkpoint_id in paragraph.get("checkpoint_ids") or []}
            ),
            None,
        )
        if (
            target_transcript_seq != int(run.job.get("input_transcript_seq") or 0)
            or not target_evidence_hash
            or target_evidence_hash != expected_evidence_hash
            or target_paragraph is None
            or (
                not (
                    run.evidence.participation
                    or run.evidence.trigger_type in {"answer_ready", "user_request"}
                    and run.job.get("work_item_id")
                )
                and int(target_paragraph.get("revision") or 0) != int(run.job.get("input_version") or 0)
            )
        ):
            raise IntelligenceEvidenceSuperseded("intelligence job evidence changed before execution")

    def _ij_load_due_source(self, run: IntelligenceJobRun) -> dict[str, Any] | None:
        run.evidence.due_source = (
            self._automatic_due_source_context(
                run.evidence.meeting_id,
                str(run.job.get("work_item_id") or ""),
                target_seq=int(run.job.get("input_transcript_seq") or 0),
            )
            if run.evidence.trigger_type == "task_due"
            else None
        )
        if run.evidence.trigger_type == "task_due" and run.evidence.due_source is None:
            return {
                "schema_version": "v2_realtime_intelligence_job_output.v1",
                "applied": False,
                "formal_event_context": None,
                "transport_mode": "automatic_coach_policy_suppressed",
                "provider_attempt_count": 0,
                "coach": {
                    "triggered": False,
                    "status": "suppressed",
                    "suppression_reason": "task_due_source_superseded",
                    "pi_provider_attempted": False,
                },
            }
        if run.evidence.due_source is not None:
            run.evidence.new_segments = run.evidence.due_source["fresh_segments"]
            run.evidence.context = run.evidence.due_source["sources"][:3]
        return None

    def _ij_resolve_current_answer(self, run: IntelligenceJobRun) -> None:
        run.evidence.snapshot = self.v2_persistence.get_snapshot(run.evidence.meeting_id, segment_limit=100)
        run.evidence.topic = run.evidence.snapshot.get("current_topic") or {}
        requested_answer_id = (
            str(run.job.get("work_item_id") or "").strip()
            if run.evidence.trigger_type in {"answer_ready", "user_request"}
            else ""
        )
        run.evidence.current_answer = (
            next(
                (
                    item
                    for item in reversed(run.evidence.snapshot.get("suggestions") or [])
                    if str(item.get("kind") or "") == "answer"
                    and str(item.get("status") or "") != "superseded"
                    and str(item.get("suggestion_id") or "") == requested_answer_id
                ),
                None,
            )
            if requested_answer_id
            else None
        )
        if (
            run.evidence.current_answer is None
            and run.evidence.trigger_type != "answer_ready"
            and not run.evidence.participation
        ):
            run.evidence.current_answer = next(
                (
                    item
                    for item in reversed(run.evidence.snapshot.get("suggestions") or [])
                    if str(item.get("kind") or "") == "answer"
                    and str(item.get("status") or "") != "superseded"
                    and int(item.get("evidence_transcript_seq") or 0) <= int(run.job.get("input_transcript_seq") or 0)
                ),
                None,
            )
        if run.evidence.trigger_type == "answer_ready" and run.evidence.current_answer is None:
            raise IntelligenceEvidenceSuperseded("answer_ready job no longer resolves to its bound Fast Answer")
        if run.evidence.participation:
            run.evidence.current_answer = None
        run.evidence.current_answer_context_ids = (
            [
                str(item.get("segment_id") or "")
                for item in run.evidence.snapshot.get("segments") or []
                if int(item.get("transcript_seq") or 0)
                <= int(run.evidence.current_answer.get("evidence_transcript_seq") or 0)
                and str(item.get("segment_id") or "").strip()
            ][-12:]
            if run.evidence.current_answer is not None
            else []
        )

    def _ij_build_rolling_state(self, run: IntelligenceJobRun) -> None:
        run.evidence.rolling_state = {
            "topic": {
                "title": str(run.evidence.topic.get("text") or ""),
                "summary": str((run.evidence.topic.get("evidence") or {}).get("summary") or ""),
            }
            if run.evidence.topic
            else None,
            "open_items": [
                {
                    "id": str(item.get("id") or ""),
                    "type": kind,
                    "text": str(item.get("text") or ""),
                    "status": str(item.get("status") or ""),
                }
                for kind, items in (
                    ("decision", run.evidence.snapshot.get("decision_candidates") or []),
                    ("action_item", run.evidence.snapshot.get("action_items") or []),
                    ("risk", run.evidence.snapshot.get("risks") or []),
                    ("open_question", run.evidence.snapshot.get("open_questions") or []),
                )
                for item in items[-24:]
            ],
            "current_answer": (
                {
                    "answer_id": str(run.evidence.current_answer.get("suggestion_id") or "") or None,
                    "evidence_segment_id": str(run.evidence.current_answer.get("evidence_segment_id") or "") or None,
                    "context_evidence_segment_ids": run.evidence.current_answer_context_ids,
                    "question": str(run.evidence.current_answer.get("question_text") or "")[:1_000],
                    "answer": str(
                        run.evidence.current_answer.get("text") or run.evidence.current_answer.get("draft_text") or ""
                    )[:2_000],
                    "status": str(run.evidence.current_answer.get("status") or "draft"),
                    "error_class": str(run.evidence.current_answer.get("error_class") or "") or None,
                }
                if run.evidence.current_answer is not None
                else None
            ),
            "version": int(run.job.get("input_transcript_seq") or run.job.get("input_version") or 1),
        }

    def _ij_select_retrieval_context(self, run: IntelligenceJobRun) -> None:
        run.evidence.preparation = (
            self.meeting_preparation_store.get(run.evidence.meeting_id)
            if self.meeting_preparation_store is not None
            else None
        )
        if run.evidence.participation:
            run.evidence.rolling_state.update(
                {
                    "topic": {"title": run.evidence.request_metadata["discussion_context"].get("current_problem", "")},
                    "open_items": [],
                    "current_answer": None,
                    "discussion": {
                        "topic_id": run.evidence.request_metadata["topic_id"],
                        **run.evidence.request_metadata["discussion_context"],
                    },
                }
            )
        run.evidence.semantic_windows = _v2_intelligence_semantic_windows(
            self.v2_persistence,
            meeting_id=run.evidence.meeting_id,
            segments=[*run.evidence.context, *run.evidence.new_segments],
        )
        active_segment_ids = {
            str(segment.get("segment_id") or "") for segment in (*run.evidence.context, *run.evidence.new_segments)
        }
        run.evidence.retrieval_segments = (
            run.evidence.participation_retrieval
            if run.evidence.participation
            else run.evidence.due_source["sources"][3 : 3 + MAX_RETRIEVAL_PARAGRAPHS]
            if run.evidence.due_source is not None
            else [
                segment
                for segment in _v2_complete_transcript(self.v2_persistence, run.evidence.meeting_id)
                if str(segment.get("segment_id") or "") not in active_segment_ids
                and int(segment.get("transcript_seq") or 0) < int(run.evidence.target.get("transcript_seq") or 0)
            ][-MAX_RETRIEVAL_PARAGRAPHS:]
        )
        if run.evidence.participation or run.evidence.due_source is not None:
            run.evidence.semantic_windows = _v2_intelligence_semantic_windows(
                self.v2_persistence,
                meeting_id=run.evidence.meeting_id,
                segments=[*run.evidence.context, *run.evidence.retrieval_segments, *run.evidence.new_segments],
            )
        if run.evidence.due_source is not None:
            # The newest Answer/topic/entity may belong to the other audio
            # track. Due work keeps its own immutable card as rolling context.
            run.evidence.rolling_state.update({"topic": None, "open_items": [], "current_answer": None})
        run.evidence.selected_knowledge = (
            self.knowledge_repository.get_meeting_context(run.evidence.meeting_id)
            if self.knowledge_repository is not None
            else {}
        )
        run.evidence.project_outcomes = getattr(self.app.state, "project_outcomes", None)

    async def _ij_load_material_context(self, run: IntelligenceJobRun) -> None:
        run.evidence.project_context = (
            await asyncio.to_thread(run.evidence.project_outcomes.context_for_meeting, run.evidence.meeting_id)
            if run.evidence.project_outcomes is not None
            else {}
        )
        input_snapshot = self.v2_persistence.get_coach_input_context(
            run.evidence.meeting_id,
            run.evidence.preparation.preset_id if run.evidence.preparation is not None else "general",
        )
        run.evidence.input_binding, run.evidence.user_memory = (
            input_snapshot["input_context"],
            input_snapshot["user_memory"],
        )
        if run.evidence.participation:
            run.evidence.input_binding = run.evidence.request_metadata["input_context"]
            run.evidence.user_memory = run.evidence.request_metadata["user_memory"]
        if run.evidence.project_context.get("project_id") and (
            run.evidence.project_context["project_id"] != run.evidence.input_binding["project_id"]
            or run.evidence.project_context["project_revision"] != run.evidence.input_binding["project_revision"]
        ):
            raise IntelligenceEvidenceSuperseded("project state changed while preparing coach context")
        document_query = (
            " ".join(
                str(item.get("normalized_text") or item.get("text") or "")
                for item in [*run.evidence.due_source["sources"], *run.evidence.new_segments][-3:]
            )
            if run.evidence.due_source is not None
            else str(
                run.job.get("user_request")
                or (run.evidence.current_answer or {}).get("question_text")
                or " ".join(
                    str(item.get("normalized_text") or item.get("text") or "")
                    for item in run.evidence.new_segments[-3:]
                )
            )
        )[:200]
        run.evidence.document_evidence = (
            retrieve_meeting_knowledge(
                self.knowledge_repository,
                run.evidence.meeting_id,
                document_query,
                memory_scene=run.evidence.preparation.preset_id if run.evidence.preparation is not None else "general",
                include_attachments=True,
                include_fallback=False,
            )
            if self.knowledge_repository is not None
            else []
        )
        if run.evidence.participation:
            run.evidence.document_evidence = list(run.evidence.request_metadata.get("source_evidence") or [])
        run.evidence.material_context = (
            (run.evidence.request_metadata.get("material_context") or {})
            if run.evidence.participation
            else self.v2_persistence.get_material_context(
                run.evidence.meeting_id, provided_evidence=run.evidence.document_evidence
            )
        )
