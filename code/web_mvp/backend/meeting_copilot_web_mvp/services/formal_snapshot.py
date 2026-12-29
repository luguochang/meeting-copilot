from __future__ import annotations

import time
from typing import Any, Mapping

from ..repositories.review_source import manual_segments
from .coach_follow_up import (
    _bounded_coach_runtime_history,
    _bounded_recent_context_history,
    _coach_due_work_items,
    _latest_formal_coach_decision,
    _latest_formal_coach_follow_up,
    _latest_formal_semantic_follow_up,
)
from .coach_history import _bounded_formal_coach_history
from .draft_projection import _overlay_realtime_provider_reservation, _snapshot_with_owned_asr_draft


class FormalSnapshotMixin:
    def _decorate_v2_snapshot(self, snapshot: dict[str, Any], meeting_id: str) -> dict[str, Any]:
        snapshot, transcript_capability = self._decorate_transcript_runtime(snapshot, meeting_id)
        phase = (snapshot.get("runtime") or {}).get("phase")
        if self.v2_persistence is not None:
            history = self.copilot_v2.snapshot(meeting_id, snapshot["last_seq"], phase)
            if history is not None:
                snapshot["copilot_v2"] = history
        if self.v2_persistence is None or self.v2_persistence.semantic_projection_mode != "llm_first":
            return self._recording_review_state(snapshot)
        projected, coach_runtime_history = self._build_formal_meeting_snapshot(meeting_id, snapshot)

        final = self._decorate_formal_snapshot_runtime(
            meeting_id, projected, transcript_capability, coach_runtime_history,
        )
        return self._recording_review_state(final)

    @staticmethod
    def _recording_review_state(snapshot):
        audio = snapshot.get("audio") or {}
        if audio.get("status") == "partial_failure" or audio.get("gaps"):
            snapshot.setdefault("diagnostics", {})["recording_integrity"] = {
                "confirmed_duration_ms": audio.get("confirmed_duration_ms"),
                "gaps": audio.get("gaps") or [],
            }
        elif audio.get("status") == "saved":
            transcript = (snapshot.get("documents") or {}).get("transcript") or {}
            authored = transcript.get("user_final") or {}
            imported = snapshot.get("import_job") or {}
            has_text = bool(manual_segments(authored.get("content"))) if authored.get("modified") else any(
                str(item.get("normalized_text") or item.get("text") or "").strip()
                for item in snapshot.get("segments") or []
            )
            if not has_text and imported.get("status") not in {"pending", "deferred", "running", "retry_wait"}:
                snapshot["review_status"] = {
                    "code": "recording_only", "message": "已保存录音，未识别到有效发言",
                    "retryable": False, "actions": ["playback", "transcript_recovery"],
                }
        return snapshot

    def _decorate_transcript_runtime(self, snapshot, meeting_id):
        snapshot = {
            **snapshot,
            "live_analysis_profile": self._live_analysis_profile(meeting_id),
            "live_analysis_profile_locked": self._live_analysis_profile_locked(meeting_id),
            "correction_mode": self._meeting_correction_mode(meeting_id),
            "correction_mode_locked": self._meeting_correction_mode_locked(meeting_id),
        }
        if snapshot.get("import_job"):
            snapshot["import_job"] = self._public_import_job(snapshot["import_job"])
        try:
            own_asr_record = self.asr_live_repo.get(meeting_id)
        except KeyError:
            own_asr_record = None
        if own_asr_record is not None:
            snapshot["correction_runtime"] = {
                key: own_asr_record.get(key)
                for key in (
                    "requested_correction_mode",
                    "effective_correction_mode",
                    "correction_fallback_reason",
                )
            }
        snapshot = _snapshot_with_owned_asr_draft(
            snapshot, meeting_id=meeting_id, live_record=own_asr_record, persistence=self.v2_persistence
        )
        transcript_capability = snapshot["runtime"]["ai"]["capabilities"]["transcript"]
        correction_availability_status = self._current_correction_availability()
        diagnostics = dict(snapshot.get("diagnostics") or {})
        diagnostics["correction_availability"] = correction_availability_status
        snapshot["diagnostics"] = diagnostics
        # An L2 outage does not make official ASR text invalid or turn off Pi.
        # Keep more specific ASR/draft failures visible; only replace an L2
        # pending indicator, and do not imply background work on ended meetings.
        if (
            snapshot["runtime"].get("phase") != "ended"
            and transcript_capability.get("reason") == "asr_original_saved"
            and not transcript_capability.get("error_class")
            and any(s.get("correction_status") in {"pending", "processing"} for s in snapshot.get("segments") or [])
            and correction_availability_status["state"] != "closed"
        ):
            transcript_capability = {
                "state": "active"
                if correction_availability_status["state"] == "disabled"
                else "busy"
                if correction_availability_status["state"] == "half_open"
                else "paused",
                "label": correction_availability_status["message"],
                "reason": "asr_original_saved",
                "detail": "收音与识别原文保留，实时教练使用已确认文字独立运行。",
                "error_class": correction_availability_status.get("reason"),
            }
            snapshot["runtime"]["ai"]["capabilities"]["transcript"] = transcript_capability
        return snapshot, transcript_capability

    def _formal_coach_snapshot_history(self, formal_events, snapshot):
        # Snapshots power the searchable meeting archive. Runtime prompts keep
        # their bounded history, but reading must not discard older revisions.
        coach_history = _bounded_formal_coach_history(formal_events, limit=len(formal_events))
        current_answer_id = next(
            (
                str(item.get("suggestion_id") or "").strip()
                for item in reversed(snapshot.get("suggestions") or [])
                if isinstance(item, Mapping)
                and item.get("kind") == "answer"
                and item.get("status") != "superseded"
                and str(item.get("suggestion_id") or "").strip()
            ),
            None,
        )
        current_coach_follow_up = _latest_formal_coach_follow_up(
            formal_events,
            current_answer_id=current_answer_id,
        )
        current_coach_decision = _latest_formal_coach_decision(formal_events)
        current_semantic_follow_up = _latest_formal_semantic_follow_up(formal_events)
        recent_context_history = _bounded_recent_context_history(formal_events)
        coach_runtime_history = _bounded_coach_runtime_history(formal_events, limit=len(formal_events))
        return (
            coach_history,
            current_coach_follow_up,
            current_coach_decision,
            current_semantic_follow_up,
            recent_context_history,
            coach_runtime_history,
        )

    def _overlay_coach_reservations(
        self,
        snapshot,
        current_coach_follow_up,
        current_coach_decision,
        coach_history,
    ):
        reservation_states = snapshot.get("realtime_provider_reservations")
        if not isinstance(reservation_states, Mapping):
            reservation_states = {}

        def overlay_authoritative_reservation(value: Any) -> Any:
            if not isinstance(value, Mapping):
                return value
            embedded = value.get("provider_reservation")
            if not isinstance(embedded, Mapping):
                return value
            reservation_id = str(embedded.get("reservation_id") or "").strip()
            authoritative = reservation_states.get(reservation_id)
            return _overlay_realtime_provider_reservation(value, authoritative)

        current_coach_follow_up = overlay_authoritative_reservation(current_coach_follow_up)
        current_coach_decision = overlay_authoritative_reservation(current_coach_decision)
        coach_history = [overlay_authoritative_reservation(entry) for entry in coach_history]
        return current_coach_follow_up, current_coach_decision, coach_history

    def _formal_event_projection(self, formal_events):
        by_projection: dict[tuple[str, str], dict[str, Any]] = {}
        for event in formal_events:
            event_type = str(event.get("type") or "")
            by_projection[(event_type, str(event.get("aggregate_id") or ""))] = event

        def project_item(item: Any, event_type: str) -> dict[str, Any] | None:
            if not isinstance(item, dict):
                return None
            item_id = str(item.get("id") or "")
            event = by_projection.get((event_type, item_id))
            if event is None:
                return None
            payload = dict(event.get("payload") or {})
            return {
                **item,
                "source": payload.get("source"),
                "job_id": payload.get("job_id"),
                "batch_id": payload.get("batch_id"),
                "provider": payload.get("provider"),
                "model": payload.get("model"),
                "llm_called": payload.get("llm_called"),
                "formal_evidence": payload.get("evidence"),
            }

        return by_projection, project_item

    def _project_formal_current_topic(self, snapshot, by_projection):
        current_topic = snapshot.get("current_topic")
        topic_event = by_projection.get(("meeting.topic.updated", "current-topic"))
        if topic_event is None:
            current_topic = None
        elif isinstance(current_topic, dict):
            topic_payload = dict(topic_event.get("payload") or {})
            current_topic = {
                **current_topic,
                "source": topic_payload.get("source"),
                "job_id": topic_payload.get("job_id"),
                "batch_id": topic_payload.get("batch_id"),
                "provider": topic_payload.get("provider"),
                "model": topic_payload.get("model"),
                "llm_called": topic_payload.get("llm_called"),
                "formal_evidence": topic_payload.get("evidence"),
            }
        return current_topic

    def _project_formal_meeting_items(
        self, snapshot, current_topic, project_item, current_coach_follow_up, current_semantic_follow_up,
        current_coach_decision, coach_history, formal_events, recent_context_history,
    ):
        projected = {
            **snapshot,
            # Legacy follow-up suggestions are intentionally hidden in
            # llm_first mode because the formal Pi projection below is their
            # source of truth. Fast Answer is a separate durable lane: it has
            # no Pi event equivalent and must survive snapshot hydration so a
            # refresh or SSE reconnect cannot make a valid answer disappear.
            "suggestions": [
                item
                for item in snapshot.get("suggestions") or []
                if isinstance(item, Mapping) and item.get("kind") == "answer"
            ],
            "current_topic": current_topic,
            "open_questions": [
                item for item in (
                    project_item(value, "meeting.open_question.updated")
                    for value in snapshot.get("open_questions") or []
                ) if item is not None
            ],
            "decision_candidates": [
                item for item in (
                    project_item(value, "meeting.decision.updated")
                    for value in snapshot.get("decision_candidates") or []
                ) if item is not None
            ],
            "action_items": [
                item for item in (
                    project_item(value, "meeting.action_item.updated")
                    for value in snapshot.get("action_items") or []
                ) if item is not None
            ],
            "risks": [
                item for item in (
                    project_item(value, "meeting.risk.updated")
                    for value in snapshot.get("risks") or []
                ) if item is not None
            ],
            "follow_up": current_coach_follow_up,
            # The web client intentionally refuses a Pi card carried only in
            # the legacy follow_up field once a provenance decision exists.
            # Hydrate the canonical lane as well so refresh/re-entry renders
            # the same current card that the realtime event delivered.
            "coach_intervention": current_coach_follow_up,
            "semantic_follow_up": current_semantic_follow_up,
            "coach_decision": current_coach_decision,
            "coach_history": coach_history,
            "coach_due_items": _coach_due_work_items(
                formal_events,
                now_ms=time.time_ns() // 1_000_000,
            ),
            "recent_context_history": recent_context_history,
        }
        return projected

    def _build_formal_meeting_snapshot(self, meeting_id, snapshot):
        formal_events = self._all_v2_formal_events(meeting_id)
        (
            coach_history,
            current_coach_follow_up,
            current_coach_decision,
            current_semantic_follow_up,
            recent_context_history,
            coach_runtime_history,
        ) = self._formal_coach_snapshot_history(
            formal_events,
            snapshot,
        )
        current_coach_follow_up, current_coach_decision, coach_history = self._overlay_coach_reservations(
            snapshot,
            current_coach_follow_up,
            current_coach_decision,
            coach_history,
        )
        by_projection, project_item = self._formal_event_projection(formal_events)

        current_topic = self._project_formal_current_topic(snapshot, by_projection)
        projected = self._project_formal_meeting_items(
            snapshot,
            current_topic,
            project_item,
            current_coach_follow_up,
            current_semantic_follow_up,
            current_coach_decision,
            coach_history,
            formal_events,
            recent_context_history,
        )
        return projected, coach_runtime_history
