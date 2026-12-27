from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from meeting_copilot_web_mvp import audio_assets
from meeting_copilot_web_mvp.pi_evidence_registry import PiEvidenceRegistry


class CapturePolicyMixin:
    def _create_evidence_registry(self, meeting_id: str) -> PiEvidenceRegistry:
        preparation = (
            self.meeting_preparation_store.get(meeting_id) if self.meeting_preparation_store is not None else None
        )
        return PiEvidenceRegistry(
            self.v2_persistence,
            meeting_id=meeting_id,
            knowledge_repository=self.knowledge_repository,
            project_outcomes=getattr(self.app.state, "project_outcomes", None),
            memory_scene=preparation.preset_id if preparation is not None else "general",
        )

    def _recording_asset_lock(self, meeting_id: str) -> threading.Lock:
        with self.recording_asset_locks_guard:
            return self.recording_asset_locks.setdefault(meeting_id, threading.Lock())

    def _delete_audio_asset_locked(
        self,
        meeting_id: str,
        audio: dict[str, Any],
    ) -> str:
        with self._recording_asset_lock(meeting_id):
            return audio_assets.delete_audio_asset(self.data_dir_path, audio)

    def _delete_recording_directory_if_present(self, meeting_id: str) -> None:
        if self.data_dir_path is None:
            return
        with self._recording_asset_lock(meeting_id):
            session_dir = audio_assets.safe_audio_path(
                self.data_dir_path,
                Path("audio_assets") / meeting_id,
            )
            if not session_dir.exists():
                return
            audio_assets.delete_audio_asset(
                self.data_dir_path,
                {"relative_path": f"audio_assets/{meeting_id}/audio.wav"},
            )

    async def _cancel_meeting_capture_tasks(self, meeting_id: str) -> int:
        capture_tasks = tuple(self.active_v2_capture_tasks.get(meeting_id, ()))
        current_task = asyncio.current_task()
        capture_tasks = tuple(task for task in capture_tasks if task is not current_task)
        for capture_task in capture_tasks:
            capture_task.cancel()
        if capture_tasks:
            await asyncio.gather(*capture_tasks, return_exceptions=True)
        return len(capture_tasks)

    async def _begin_deletion_fence(self, meeting_id: str) -> dict[str, Any] | None:
        deletion_job = (
            self.v2_persistence.create_deletion_job(
                meeting_id=meeting_id,
                managed_paths=[f"audio_assets/{meeting_id}"],
                now_ms=time.time_ns() // 1_000_000,
            )
            if self.v2_persistence is not None
            else None
        )
        await self._cancel_meeting_capture_tasks(meeting_id)
        return deletion_job

    async def _complete_deletion_facts(
        self,
        deletion_job: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if deletion_job is None or self.v2_persistence is None:
            return None

        await asyncio.to_thread(
            self._delete_recording_directory_if_present,
            str(deletion_job["meeting_id"]),
        )

        def complete() -> dict[str, Any]:
            running = self.v2_persistence.mark_deletion_running(
                job_id=str(deletion_job["id"]),
                now_ms=time.time_ns() // 1_000_000,
            )
            return self.v2_persistence.complete_deletion_and_purge(
                job_id=str(running["id"]),
                now_ms=time.time_ns() // 1_000_000,
            )

        return await asyncio.to_thread(complete)

    def _transcript_source_track(self, audio_source: Any) -> str | None:
        normalized = str(audio_source or "").strip().lower()
        if normalized in {
            "microphone",
            "browser_live_mic",
            "simulated_realtime_wav",
            "speaker_loopback",
            "tauri_native_mic",
            "native_microphone_streaming",
        }:
            return "microphone"
        if normalized in {"system_audio", "tauri_system_audio", "macos_system_audio"}:
            return "system_audio"
        if normalized in {"uploaded_file", "imported_file"}:
            return "uploaded_file"
        return None

    def _uses_source_segment_namespace(self, audio_source: Any) -> bool:
        return str(audio_source or "").strip().lower() in {
            "tauri_native_mic",
            "native_microphone_streaming",
            "tauri_system_audio",
            "macos_system_audio",
        }

    def _recording_timeline_offset_ms(
        self,
        meeting_id: str,
        *,
        track: str | None,
        epoch: int,
    ) -> int:
        if self.v2_persistence is None or track not in {"microphone", "system_audio"} or epoch <= 0:
            return 0
        deadline = time.monotonic() + 0.75
        while True:
            previous = [
                recording
                for recording in self.v2_persistence.list_recording_sessions(meeting_id)
                if str(recording.get("track") or "") == track and int(recording.get("epoch") or 0) < epoch
            ]
            if not any(str(recording.get("status") or "") == "active" for recording in previous):
                return sum(max(0, int(recording.get("duration_ms") or 0)) for recording in previous)
            if time.monotonic() >= deadline:
                return sum(max(0, int(recording.get("duration_ms") or 0)) for recording in previous)
            time.sleep(0.01)

    def _latest_track_transcript_end_ms(self, meeting_id: str, track: str | None) -> int | None:
        if self.v2_persistence is None or track not in {"microphone", "system_audio"}:
            return None
        segments = self.v2_persistence.get_snapshot(meeting_id, segment_limit=1_000).get("segments") or []
        ends = [
            int(segment.get("ended_at_ms") or 0)
            for segment in segments
            if str(segment.get("source_track") or "") == track
        ]
        return max(ends) if ends else None

    def _capture_event_timeline_adjustment_ms(
        self,
        event: Mapping[str, Any],
        recording: Mapping[str, Any] | None,
    ) -> int:
        if recording is None:
            return 0
        recording_offset_ms = max(0, int(recording.get("timeline_offset_ms") or 0))
        previous_end_ms = recording.get("previous_transcript_end_ms")
        if recording_offset_ms <= 0 or previous_end_ms is None:
            return recording_offset_ms
        previous_end_ms = max(0, int(previous_end_ms))
        raw_start_ms = max(0, int(event.get("start_ms") or 0))
        # Resident ASR may resume its clock from the last final while a fresh
        # recognizer starts again at zero. Only add the missing delta in the
        # former case; adding the whole recording offset duplicates time.
        if raw_start_ms >= max(0, previous_end_ms - 250):
            return max(0, recording_offset_ms - previous_end_ms)
        return recording_offset_ms

    def _commit_v2_final(self, session_id: str, event: dict[str, Any]) -> dict[str, Any] | None:
        # A concurrent preparation PUT cannot switch engines during a final.
        with self.live_profile_guard:
            return self._commit_v2_final_with_profile(session_id, event)
