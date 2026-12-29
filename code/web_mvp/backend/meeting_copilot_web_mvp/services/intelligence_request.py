from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp.realtime_intelligence import RealtimeIntelligenceRequest

from .intelligence_input import _v2_intelligence_role_hint, _v2_intelligence_source_track
from .intelligence_job_state import IntelligenceJobRun


class IntelligenceRequestMixin:
    def _ij_new_paragraphs(self, run: IntelligenceJobRun) -> Any:
        return [
            {
                "id": str(segment.get("segment_id") or ""),
                "text": str(segment.get("normalized_text") or segment.get("text") or ""),
                "revision": int(segment.get("revision") or 1),
                "start_ms": segment.get("started_at_ms"),
                "end_ms": segment.get("ended_at_ms"),
                "speaker": segment.get("speaker_label") or segment.get("speaker_id"),
                "speaker_confidence": segment.get("speaker_confidence"),
                "source_track": _v2_intelligence_source_track(segment.get("source_track")),
                "role_hint": _v2_intelligence_role_hint(segment.get("source_track")),
                "correction_status": segment.get("correction_status") or "unknown",
            }
            for segment in run.evidence.new_segments
        ]

    def _ij_context_paragraphs(self, run: IntelligenceJobRun) -> Any:
        return [
            {
                "id": str(segment.get("segment_id") or ""),
                "text": str(segment.get("normalized_text") or segment.get("text") or ""),
                "revision": int(segment.get("revision") or 1),
                "start_ms": segment.get("started_at_ms"),
                "end_ms": segment.get("ended_at_ms"),
                "speaker": segment.get("speaker_label") or segment.get("speaker_id"),
                "speaker_confidence": segment.get("speaker_confidence"),
                "source_track": _v2_intelligence_source_track(segment.get("source_track")),
                "role_hint": _v2_intelligence_role_hint(segment.get("source_track")),
                "correction_status": segment.get("correction_status") or "unknown",
            }
            for segment in run.evidence.context
        ]

    def _ij_retrieval_paragraphs(self, run: IntelligenceJobRun) -> Any:
        return [
            {
                "id": str(segment.get("segment_id") or ""),
                "text": str(segment.get("normalized_text") or segment.get("text") or "")[:2_000],
                "revision": int(segment.get("revision") or 1),
                "start_ms": segment.get("started_at_ms"),
                "end_ms": segment.get("ended_at_ms"),
                "speaker": segment.get("speaker_label") or segment.get("speaker_id"),
                "speaker_confidence": segment.get("speaker_confidence"),
                "source_track": _v2_intelligence_source_track(segment.get("source_track")),
                "role_hint": _v2_intelligence_role_hint(segment.get("source_track")),
                "correction_status": segment.get("correction_status") or "unknown",
            }
            for segment in run.evidence.retrieval_segments
            if str(segment.get("normalized_text") or segment.get("text") or "").strip()
        ]

    def _ij_build_request(self, run: IntelligenceJobRun) -> None:
        run.evidence.request = RealtimeIntelligenceRequest.from_payload(
            meeting_id=run.evidence.meeting_id,
            state_revision=int(run.job.get("input_transcript_seq") or run.job.get("input_version") or 1),
            trigger_type=run.evidence.trigger_type,
            work_item_id=run.job.get("work_item_id"),
            user_request=run.job.get("user_request"),
            coach_profile="participation" if run.evidence.participation else "legacy",
            request_metadata=run.evidence.request_metadata,
            new_paragraphs=self._ij_new_paragraphs(run),
            context_paragraphs=self._ij_context_paragraphs(run),
            retrieval_paragraphs=self._ij_retrieval_paragraphs(run),
            semantic_windows=run.evidence.semantic_windows,
            rolling_state=run.evidence.rolling_state,
            glossary=[*(list(run.evidence.preparation.hotwords) if run.evidence.preparation is not None else []), *run.evidence.user_memory.get("hotwords", [])],
            meeting_goal=(
                "；".join(
                    value
                    for value in (
                        run.evidence.preparation.meeting_goal,
                        f"参会角色：{run.evidence.preparation.participant_role}" if run.evidence.preparation.participant_role else None,
                        f"重点关注：{'、'.join(run.evidence.preparation.focus_points)}" if run.evidence.preparation.focus_points else None,
                        f"输出格式：{run.evidence.preparation.output_format}",
                    )
                    if value
                )
                if run.evidence.preparation is not None
                else None
            ),
            coach_skill_id=(run.evidence.preparation.preset_id if run.evidence.preparation is not None else "general"),
            participant_role=(run.evidence.preparation.participant_role if run.evidence.preparation is not None else None),
            focus_points=(run.evidence.preparation.focus_points if run.evidence.preparation is not None else ()),
            allow_paragraph_revisions=False,
            document_evidence=run.evidence.document_evidence,
            input_context=run.evidence.input_binding,
            user_memory={key: run.evidence.user_memory[key] for key in ("terms", "preferences")},
            knowledge_context={
                **run.evidence.material_context,
                **{key: run.evidence.selected_knowledge.get(key) for key in ("project_id", "folder_id", "selection_mode", "context_revision")},
                "selected_document_count": len(run.evidence.selected_knowledge.get("selected_document_ids") or []),
                "project_state": run.evidence.project_context, "project_revision": run.evidence.project_context.get("project_revision"),
            },
        )
        run.policy.coach_priority_mode = (
            "realtime" if run.evidence.request_metadata.get("automatic_direct") is True else
            "deep"
            if run.evidence.trigger_type in {"user_request", "task_due", "answer_ready", "discussion_update"}
            else "realtime"
        )
        # Preflight can reject stale or answer-owned evidence without reading credentials.
        run.policy.coach_enabled = self.copilot_v2.selected_profile() is not None
        run.policy.proactive_policy = (run.evidence.preparation.proactive_suggestion_policy if run.evidence.preparation is not None
            else run.evidence.user_memory.get("preferences", {}).get("suggestion_policy", "low_frequency"))
        run.policy.coach_enabled = run.policy.coach_enabled and (run.evidence.trigger_type == "user_request" or run.policy.proactive_policy != "off")
