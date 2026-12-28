from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from ..audio_assets import resolve_realtime_recording_layout
from .validation import _required


class RecordingRecoveryMixin:
    def recover_interrupted_recordings(self, *, now_ms: int) -> list[str]:
        """Mark meetings left live by a previous backend process as interrupted."""

        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            meeting_ids = [
                str(row["id"])
                for row in self._conn.execute("SELECT id FROM meetings WHERE state = 'live' ORDER BY id").fetchall()
            ]
            for meeting_id in meeting_ids:
                self._conn.execute(
                    "UPDATE meetings SET state = 'interrupted', revision = revision + 1, "
                    "updated_at_ms = ? WHERE id = ? AND state = 'live'",
                    (now_ms, meeting_id),
                )
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="recording.interrupted",
                    aggregate_type="meeting",
                    aggregate_id=meeting_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"recording.interrupted:{now_ms}",
                    payload={
                        "meeting_id": meeting_id,
                        "state": "interrupted",
                        "recoverable": True,
                    },
                    correlation_id=meeting_id,
                )
        return meeting_ids

    def recover_expired_recording_leases(self, *, now_ms: int) -> list[str]:
        """Recover only capture sessions whose durable lease has expired."""

        now_ms = max(0, int(now_ms))
        recovered_meeting_ids: list[str] = []
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE status = 'active' "
                "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ? "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_sessions.meeting_id) "
                "ORDER BY meeting_id, track, epoch",
                (now_ms,),
            ).fetchall()
            for row in rows:
                meeting_id = self._interrupt_recording_row_locked(
                    row,
                    now_ms=now_ms,
                    error_class="capture_lease_expired",
                )
                if meeting_id is not None and meeting_id not in recovered_meeting_ids:
                    recovered_meeting_ids.append(meeting_id)
        return recovered_meeting_ids

    def recover_abandoned_recording_leases(
        self,
        *,
        expected_recordings: list[Mapping[str, Any]],
        now_ms: int,
    ) -> list[str]:
        """Interrupt exact capture generations abandoned by a prior runtime."""

        now_ms = max(0, int(now_ms))
        recovered_meeting_ids: list[str] = []
        with self._write_transaction():
            for expected in expected_recordings:
                meeting_id = _required(str(expected.get("meeting_id") or ""), "meeting_id")
                track = _required(str(expected.get("track") or ""), "track")
                lease_owner = _required(
                    str(expected.get("lease_owner") or ""),
                    "lease_owner",
                )
                epoch = int(expected.get("epoch") or 0)
                capture_generation = int(expected.get("capture_generation") or 0)
                if epoch < 0 or capture_generation <= 0:
                    raise ValueError("recording recovery identity is invalid")
                row = self._conn.execute(
                    "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? "
                    "AND epoch = ? AND status = 'active' AND capture_generation = ? "
                    "AND lease_owner = ? AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                    "WHERE t.meeting_id = recording_sessions.meeting_id)",
                    (meeting_id, track, epoch, capture_generation, lease_owner),
                ).fetchone()
                if row is None:
                    continue
                recovered_id = self._interrupt_recording_row_locked(
                    row,
                    now_ms=now_ms,
                    error_class="runtime_restarted",
                )
                if recovered_id is not None and recovered_id not in recovered_meeting_ids:
                    recovered_meeting_ids.append(recovered_id)
        return recovered_meeting_ids

    def _interrupt_recording_row_locked(
        self,
        row: sqlite3.Row,
        *,
        now_ms: int,
        error_class: str,
    ) -> str | None:
        meeting_id = str(row["meeting_id"])
        updated = self._conn.execute(
            "UPDATE recording_sessions SET status = 'interrupted', lease_owner = NULL, "
            "lease_until_ms = NULL, error_class = ?, sealed_at_ms = ?, updated_at_ms = ? "
            "WHERE meeting_id = ? AND track = ? AND epoch = ? AND status = 'active' "
            "AND capture_generation = ? AND lease_owner = ?",
            (
                error_class,
                now_ms,
                now_ms,
                meeting_id,
                row["track"],
                int(row["epoch"]),
                int(row["capture_generation"]),
                row["lease_owner"],
            ),
        )
        if updated.rowcount != 1:
            return None
        self._conn.execute(
            "UPDATE meetings SET state = CASE WHEN state = 'live' THEN 'interrupted' ELSE state END, "
            "revision = revision + CASE WHEN state = 'live' THEN 1 ELSE 0 END, "
            "updated_at_ms = ? WHERE id = ?",
            (now_ms, meeting_id),
        )
        updated_row = self._conn.execute(
            "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (meeting_id, row["track"], int(row["epoch"])),
        ).fetchone()
        recording = self._recording_session_dict(updated_row)
        if int(recording["chunk_count"]) > 0:
            chunk_rows = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
                "AND status = 'committed' ORDER BY chunk_seq",
                (meeting_id, row["track"], int(row["epoch"])),
            ).fetchall()
            layout = resolve_realtime_recording_layout(
                recording=recording, chunks=[self._audio_chunk_dict(chunk) for chunk in chunk_rows],
            )
            recording["output_relative_path"] = layout["output_relative_path"]
            self._conn.execute(
                "UPDATE recording_sessions SET output_relative_path = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (layout["output_relative_path"], meeting_id, row["track"], int(row["epoch"])),
            )
        self._publish_interruption_locked(meeting_id, row, recording, now_ms)
        if int(recording["chunk_count"]) > 0:
            self._enqueue_recording_export_locked(recording=recording, now_ms=now_ms)
        return meeting_id

    def list_active_recording_sessions(self) -> list[dict[str, Any]]:
        """Return active captures so a fresh packaged runtime can fence its predecessor."""

        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE status = 'active' "
                "AND lease_owner IS NOT NULL AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_sessions.meeting_id) "
                "ORDER BY meeting_id, track, epoch"
            ).fetchall()
        return [self._recording_session_dict(row) for row in rows]

    def list_expired_recording_sessions(self, *, now_ms: int) -> list[dict[str, Any]]:
        """Return capture leases eligible for journal reconciliation and recovery."""

        now_ms = max(0, int(now_ms))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE status = 'active' "
                "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ? "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_sessions.meeting_id) "
                "ORDER BY meeting_id, track, epoch",
                (now_ms,),
            ).fetchall()
        return [self._recording_session_dict(row) for row in rows]

    def _publish_interruption_locked(
        self,
        meeting_id: str,
        row: sqlite3.Row,
        recording: Mapping[str, Any],
        now_ms: int,
    ) -> None:
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type="recording.interrupted",
            aggregate_type="recording_session",
            aggregate_id=f"{row['track']}:{int(row['epoch'])}",
            occurred_at_ms=now_ms,
            idempotency_key=(
                f"recording.interrupted:{row['track']}:{int(row['epoch'])}:"
                f"generation:{int(row['capture_generation'])}:"
                f"{recording.get('journal_sha256') or 'empty'}"
            ),
            payload={**recording, "recoverable": True},
            correlation_id=meeting_id,
        )
