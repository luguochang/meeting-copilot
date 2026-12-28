from __future__ import annotations

import re
import sqlite3
from typing import Any

from ..audio_assets import resolve_realtime_recording_layout
from .validation import _required


class RecordingSessionsMixin:
    def begin_recording(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        source_type: str,
        sample_rate_hz: int,
        lease_owner: str,
        lease_ms: int,
        now_ms: int,
        output_relative_path: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        source_type = _required(source_type, "source_type")
        lease_owner = _required(lease_owner, "lease_owner")
        epoch = int(epoch)
        sample_rate_hz = int(sample_rate_hz)
        lease_ms = int(lease_ms)
        now_ms = max(0, int(now_ms))
        if epoch < 0:
            raise ValueError("recording epoch must be non-negative")
        if sample_rate_hz <= 0 or lease_ms <= 0:
            raise ValueError("sample_rate_hz and lease_ms must be positive")
        if output_relative_path is not None:
            output_relative_path = resolve_realtime_recording_layout(
                recording={"meeting_id": meeting_id, "track": track, "epoch": epoch,
                           "output_relative_path": output_relative_path}, chunks=[],
            )["output_relative_path"]

        with self._write_transaction():
            existing, same_active_capture, capture_generation = self._check_capture_lease_locked(
                meeting_id=meeting_id, track=track, epoch=epoch, lease_owner=lease_owner, now_ms=now_ms,
            )
            self._upsert_capture_locked(
                meeting_id=meeting_id, track=track, epoch=epoch, source_type=source_type,
                capture_generation=capture_generation, sample_rate_hz=sample_rate_hz,
                lease_owner=lease_owner, now_ms=now_ms, lease_ms=lease_ms,
                output_relative_path=output_relative_path, existing=existing,
            )
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            recording = self._recording_session_dict(row)
            if existing is None or not same_active_capture:
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="recording.started",
                    aggregate_type="recording_session",
                    aggregate_id=f"{track}:{epoch}",
                    occurred_at_ms=now_ms,
                    idempotency_key=(f"recording.started:{track}:{epoch}:generation:{capture_generation}"),
                    payload=recording,
                    correlation_id=meeting_id,
                )
        return recording

    def _check_capture_lease_locked(
        self,
        meeting_id: str,
        track: str,
        epoch: int,
        lease_owner: str,
        now_ms: int,
    ) -> tuple[sqlite3.Row | None, bool, int]:
        self._raise_if_tombstoned_locked(meeting_id)
        self._conn.execute(
            "INSERT INTO meetings ("
            "id, state, started_at_ms, latest_seq, revision, created_at_ms, updated_at_ms"
            ") VALUES (?, 'live', ?, 0, 1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "state = CASE WHEN meetings.state = 'ended' THEN 'ended' ELSE 'live' END, "
            "updated_at_ms = excluded.updated_at_ms",
            (meeting_id, now_ms, now_ms, now_ms),
        )
        existing = self._conn.execute(
            "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (meeting_id, track, epoch),
        ).fetchone()
        if existing is not None and existing["status"] == "exporting":
            raise RuntimeError("recording cannot resume while its export is running")
        if (
            existing is not None
            and existing["status"] == "active"
            and int(existing["lease_until_ms"] or 0) > now_ms
            and existing["lease_owner"] != lease_owner
        ):
            raise RuntimeError("recording lease is already owned by another capture")
        same_active_capture = bool(
            existing is not None
            and existing["status"] == "active"
            and existing["lease_owner"] == lease_owner
            and int(existing["lease_until_ms"] or 0) > now_ms
        )
        capture_generation = (
            1 if existing is None else int(existing["capture_generation"]) + (0 if same_active_capture else 1)
        )
        return existing, same_active_capture, capture_generation

    def _upsert_capture_locked(
        self,
        meeting_id: str,
        track: str,
        epoch: int,
        source_type: str,
        capture_generation: int,
        sample_rate_hz: int,
        lease_owner: str,
        now_ms: int,
        lease_ms: int,
        output_relative_path: str | None,
        existing: sqlite3.Row | None,
    ) -> None:
        aggregate = self._recording_aggregate_locked(meeting_id, track, epoch)
        self._conn.execute(
            "INSERT INTO recording_sessions ("
            "meeting_id, track, epoch, source_type, capture_generation, status, "
            "sample_rate_hz, chunk_count, "
            "sample_count, duration_ms, file_size_bytes, lease_owner, lease_until_ms, "
            "journal_sha256, "
            "output_relative_path, started_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(meeting_id, track, epoch) DO UPDATE SET "
            "source_type = excluded.source_type, status = 'active', "
            "capture_generation = excluded.capture_generation, "
            "sample_rate_hz = excluded.sample_rate_hz, chunk_count = excluded.chunk_count, "
            "sample_count = excluded.sample_count, duration_ms = excluded.duration_ms, "
            "file_size_bytes = excluded.file_size_bytes, lease_owner = excluded.lease_owner, "
            "lease_until_ms = excluded.lease_until_ms, error_class = NULL, "
            "journal_sha256 = excluded.journal_sha256, "
            "output_relative_path = excluded.output_relative_path, "
            "completed_at_ms = NULL, updated_at_ms = excluded.updated_at_ms",
            (
                meeting_id,
                track,
                epoch,
                source_type,
                capture_generation,
                sample_rate_hz,
                aggregate["chunk_count"],
                aggregate["sample_count"],
                aggregate["duration_ms"],
                aggregate["file_size_bytes"],
                lease_owner,
                now_ms + lease_ms,
                aggregate["journal_sha256"],
                output_relative_path or f"audio_assets/{meeting_id}/audio.wav",
                now_ms if existing is None else int(existing["started_at_ms"]),
                now_ms,
            ),
        )

    def heartbeat_recording(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        lease_owner: str,
        lease_ms: int,
        now_ms: int,
    ) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        lease_owner = _required(lease_owner, "lease_owner")
        epoch = int(epoch)
        lease_ms = int(lease_ms)
        now_ms = max(0, int(now_ms))
        if epoch < 0 or lease_ms <= 0:
            raise ValueError("recording epoch must be non-negative and lease_ms positive")
        with self._write_transaction():
            if (
                self._conn.execute(
                    "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()
                is not None
            ):
                return False
            result = self._conn.execute(
                "UPDATE recording_sessions SET lease_until_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND track = ? AND epoch = ? AND status = 'active' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (
                    now_ms + lease_ms,
                    now_ms,
                    meeting_id,
                    track,
                    epoch,
                    lease_owner,
                    now_ms,
                ),
            )
        return result.rowcount == 1

    def abort_recording_setup(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        lease_owner: str,
        capture_generation: int,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Release only the exact capture lease whose writer setup failed."""

        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        lease_owner = _required(lease_owner, "lease_owner")
        epoch = int(epoch)
        capture_generation = int(capture_generation)
        now_ms = max(0, int(now_ms))
        if epoch < 0 or capture_generation <= 0:
            raise ValueError("recording setup identity is invalid")

        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? "
                "AND epoch = ? AND status = 'active' AND capture_generation = ? "
                "AND lease_owner = ?",
                (
                    meeting_id,
                    track,
                    epoch,
                    capture_generation,
                    lease_owner,
                ),
            ).fetchone()
            if row is None:
                return None
            interrupted_id = self._interrupt_recording_row_locked(
                row,
                now_ms=now_ms,
                error_class="recording_setup_failed",
            )
            if interrupted_id is None:
                return None
            current = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
        return self._recording_session_dict(current)

    def fail_recording_track(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        error_class: str,
        now_ms: int,
    ) -> dict[str, Any]:
        """Fail one input track without misrepresenting the other track as failed."""

        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        epoch = int(epoch)
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        if epoch < 0:
            raise ValueError("recording epoch must be non-negative")
        if len(error_class) > 128 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", error_class):
            raise ValueError("recording error_class is invalid")

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            if row is None:
                raise KeyError(f"recording session not found: {meeting_id}/{track}/{epoch}")
            if row["status"] == "ready":
                raise RuntimeError("a ready recording track cannot be overwritten as failed")
            if row["status"] == "failed" and row["error_class"] == error_class:
                return self._recording_session_dict(row)
            self._conn.execute(
                "UPDATE recording_sessions SET status = 'failed', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = ?, completed_at_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (error_class, now_ms, now_ms, meeting_id, track, epoch),
            )
            failed_row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            failed = self._recording_session_dict(failed_row)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="recording.track.failed",
                aggregate_type="recording_session",
                aggregate_id=f"{track}:{epoch}",
                occurred_at_ms=now_ms,
                idempotency_key=f"recording.track.failed:{track}:{epoch}:{error_class}",
                payload=failed,
                correlation_id=meeting_id,
            )
        return failed
