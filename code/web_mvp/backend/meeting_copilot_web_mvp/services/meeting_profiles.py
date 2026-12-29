from __future__ import annotations

from typing import Any, Mapping


class MeetingProfilesMixin:
    def _live_analysis_profile(self, meeting_id: str) -> str:
        override = self.copilot_v2.selected_profile()
        if override in {"participation", "legacy"}:
            return override
        preparation = (
            self.meeting_preparation_store.get(meeting_id) if self.meeting_preparation_store is not None else None
        )
        return preparation.live_analysis_profile if preparation is not None else "legacy"

    def _meeting_correction_mode(self, meeting_id: str) -> str:
        preparation = (
            self.meeting_preparation_store.get(meeting_id) if self.meeting_preparation_store is not None else None
        )
        if preparation is not None:
            return preparation.correction_mode
        # New v2 meetings default to a single pass. Legacy raw streams keep their prior contract.
        if self.v2_persistence is not None and self.v2_persistence.meeting_exists(meeting_id):
            return "llm_only"
        return "local_and_llm"

    def _meeting_correction_mode_locked(self, meeting_id: str) -> bool:
        # Mode is frozen as soon as a WS starts preparing its selected worker,
        # before the first PCM chunk. Reconnects also retain the persisted mode.
        return bool(self.active_v2_capture_tasks.get(meeting_id)) or self._live_analysis_profile_locked(meeting_id)

    def _profile_disables_automatic_job(self, job: Mapping[str, Any]) -> bool:
        trigger = str(job.get("trigger_type") or "delta")
        if trigger == "user_request":
            return False
        if self.copilot_v2.running:
            return True
        participation = self._live_analysis_profile(str(job.get("meeting_id") or "")) == "participation"
        if str(job.get("kind") or "") in {"answer", "suggestion"}:
            return participation
        if trigger == "discussion_update":
            return not participation
        return participation and trigger in {"delta", "transcript_delta", "answer_ready", "task_due"}

    def _profile_disabled_job_result(self) -> dict[str, Any]:
        return {
            "provider_attempt_count": 0,
            "provider_attempted": False,
            "called": False,
            "generated_card_count": 0,
            "reason": "live_analysis_profile_disabled",
            "coach": {"status": "suppressed", "reason": "live_analysis_profile_disabled"},
        }

    def _live_analysis_profile_locked(self, meeting_id: str) -> bool:
        if meeting_id in self.capture_input_meetings:
            return True
        if self.v2_persistence is None:
            return False
        with self.v2_persistence._lock:
            return (
                self.v2_persistence._conn.execute(
                    "SELECT 1 FROM transcript_segments WHERE meeting_id=? UNION ALL "
                    "SELECT 1 FROM audio_chunks WHERE meeting_id=? UNION ALL "
                    "SELECT 1 FROM recording_sessions WHERE meeting_id=? AND sample_count>0 LIMIT 1",
                    (meeting_id, meeting_id, meeting_id),
                ).fetchone()
                is not None
            )

    def _remembered_terms(self, meeting_id: str) -> list[dict[str, Any]]:
        memory = getattr(self.app.state, "user_memory", None)
        if memory is None or self.v2_persistence is None or not self.v2_persistence.meeting_exists(meeting_id):
            return []
        preparation = (
            self.meeting_preparation_store.get(meeting_id) if self.meeting_preparation_store is not None else None
        )
        return memory.resolve(meeting_id, preparation.preset_id if preparation else "general")["terms"]
