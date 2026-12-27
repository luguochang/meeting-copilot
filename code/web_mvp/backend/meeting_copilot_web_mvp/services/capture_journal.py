from __future__ import annotations

import time
from typing import Any

from meeting_copilot_web_mvp import audio_assets


class CaptureJournalMixin:
    def _v2_recording_track_id(self, source_type: str, explicit_track_id: object = None) -> str:
        explicit = str(explicit_track_id or "").strip()
        if explicit in {"microphone", "system_audio"}:
            return explicit
        return "system_audio" if "system_audio" in source_type else "microphone"

    def _record_v2_audio_chunk(
        self,
        session_id: str,
        chunk: dict[str, Any],
        *,
        lease_owner: str | None = None,
    ) -> dict[str, Any] | None:
        if self.v2_persistence is None:
            return None
        source_type = str(chunk.get("source_type") or "microphone")
        track = self._v2_recording_track_id(source_type, chunk.get("track_id"))
        return self.v2_persistence.record_audio_chunk(
            meeting_id=session_id,
            track=track,
            epoch=int(chunk.get("epoch") or 0),
            chunk_seq=int(chunk["sequence"] if chunk.get("sequence") is not None else chunk["chunk_index"]),
            relative_path=str(chunk["relative_path"]),
            sha256=str(chunk["sha256"]),
            sample_rate_hz=int(chunk["sample_rate_hz"]),
            sample_count=int(chunk["sample_count"]),
            duration_ms=int(chunk["duration_ms"]),
            file_size_bytes=int(chunk["file_size_bytes"]),
            captured_at_ms=(int(chunk["timestamp_ms"]) if chunk.get("timestamp_ms") is not None else None),
            source_sequence_start=chunk.get("source_sequence_start"),
            source_sequence_end=chunk.get("source_sequence_end"),
            source_timestamp_start_ms=chunk.get("source_timestamp_start_ms"),
            source_timestamp_end_ms=chunk.get("source_timestamp_end_ms"),
            now_ms=time.time_ns() // 1_000_000,
            lease_owner=lease_owner,
            lease_ms=self.recording_capture_lease_ms if lease_owner is not None else None,
        )

    def _begin_v2_recording(
        self,
        session_id: str,
        metadata: dict[str, Any],
        *,
        lease_owner: str,
    ) -> dict[str, Any] | None:
        if self.v2_persistence is None:
            return None
        source_type = str(metadata.get("source_type") or "browser_live_mic")
        track = self._v2_recording_track_id(source_type, metadata.get("track_id"))
        return self.v2_persistence.begin_recording(
            meeting_id=session_id,
            track=track,
            epoch=int(metadata.get("epoch") or 0),
            source_type=source_type,
            sample_rate_hz=int(metadata.get("sample_rate_hz") or 16_000),
            lease_owner=lease_owner,
            lease_ms=self.recording_capture_lease_ms,
            now_ms=time.time_ns() // 1_000_000,
            output_relative_path=audio_assets.realtime_audio_relative_path(
                session_id,
                track_id=metadata.get("track_id"),
                epoch=int(metadata.get("epoch") or 0),
                source_type=source_type,
            ).as_posix(),
        )

    def _heartbeat_v2_recording(
        self,
        session_id: str,
        *,
        source_type: str,
        lease_owner: str,
        track_id: str | None = None,
        epoch: int = 0,
    ) -> bool:
        if self.v2_persistence is None:
            return True
        track = self._v2_recording_track_id(source_type, track_id)
        return self.v2_persistence.heartbeat_recording(
            meeting_id=session_id,
            track=track,
            epoch=int(epoch),
            lease_owner=lease_owner,
            lease_ms=self.recording_capture_lease_ms,
            now_ms=time.time_ns() // 1_000_000,
        )

    def _authorize_v2_audio_chunk(
        self,
        session_id: str,
        chunk: dict[str, Any],
        *,
        lease_owner: str,
    ) -> bool:
        return self._heartbeat_v2_recording(
            session_id,
            source_type=str(chunk.get("source_type") or "browser_live_mic"),
            lease_owner=lease_owner,
            track_id=(str(chunk["track_id"]) if chunk.get("track_id") else None),
            epoch=int(chunk.get("epoch") or 0),
        )

    def _seal_v2_recording(
        self,
        session_id: str,
        metadata: dict[str, Any],
        *,
        lease_owner: str,
    ) -> dict[str, Any] | None:
        if self.v2_persistence is None:
            return None
        source_type = str(metadata.get("source_type") or "browser_live_mic")
        track = self._v2_recording_track_id(source_type, metadata.get("track_id"))
        epoch = int(metadata.get("epoch") or 0)
        sealed = self.v2_persistence.seal_recording_and_enqueue_export(
            meeting_id=session_id,
            track=track,
            epoch=epoch,
            lease_owner=lease_owner,
            output_relative_path=str(metadata.get("relative_path") or f"audio_assets/{session_id}/audio.wav"),
            expected_journal_sha256=(str(metadata["journal_sha256"]) if metadata.get("journal_sha256") else None),
            capture_receipt=metadata.get("capture_receipt"),
            interrupted=bool(metadata.get("interrupted")),
            now_ms=time.time_ns() // 1_000_000,
        )
        exporter = getattr(self.app.state, "recording_export_executor", None)
        if exporter is not None:
            exporter.wake()
        return sealed
