from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from ..audio_assets import audio_chunk_journal_sha256
from .projection_utils import _stable_id
from .validation import _required
from .recording_integrity import checked_capture, recording_integrity


class RecordingSealMixin:
    def recording_integrity(self, meeting_id, chunks):
        with self._lock:
            return recording_integrity(self._conn, meeting_id, chunks)

    def seal_recording_and_enqueue_export(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        lease_owner: str,
        output_relative_path: str,
        expected_journal_sha256: str | None = None,
        capture_receipt: Mapping[str, Any] | None = None,
        interrupted: bool,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        lease_owner = _required(lease_owner, "lease_owner")
        output_relative_path = _required(output_relative_path, "output_relative_path")
        epoch = int(epoch)
        now_ms = max(0, int(now_ms))
        if epoch < 0:
            raise ValueError("recording epoch must be non-negative")

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            existing = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            if existing is None:
                raise KeyError(f"recording session not found: {meeting_id}/{track}/{epoch}")
            aggregate = self._recording_aggregate_locked(meeting_id, track, epoch)
            aggregate_journal = str(aggregate["journal_sha256"])
            expected_journal = str(expected_journal_sha256 or "").strip() or None
            if existing["status"] != "active":
                return self._read_terminal_capture_locked(
                    meeting_id=meeting_id, track=track, epoch=epoch, existing=existing,
                    expected_journal=expected_journal, aggregate_journal=aggregate_journal,
                )
            if existing["lease_owner"] != lease_owner or int(existing["lease_until_ms"] or 0) <= now_ms:
                raise RuntimeError("recording lease was lost before sealing")
            if expected_journal is not None and expected_journal != aggregate_journal:
                raise RuntimeError("recording journal changed before sealing")
            empty_recording, recording = self._seal_capture_locked(
                meeting_id=meeting_id, track=track, epoch=epoch, aggregate=aggregate,
                interrupted=interrupted, output_relative_path=output_relative_path, now_ms=now_ms,
            )
            recording = checked_capture(recording, capture_receipt, aggregate)
            self._publish_seal_event_locked(
                meeting_id=meeting_id, track=track, epoch=epoch, recording=recording, aggregate=aggregate,
                interrupted=interrupted, empty_recording=empty_recording, now_ms=now_ms,
            )
            export = None if empty_recording else self._enqueue_recording_export_locked(
                recording=recording, now_ms=now_ms,
            )
        return {"recording": recording, "export": export}

    def _read_terminal_capture_locked(
        self,
        meeting_id: str,
        track: str,
        epoch: int,
        existing: sqlite3.Row,
        expected_journal: str | None,
        aggregate_journal: str,
    ) -> dict[str, Any]:
        terminal_journal = str(existing["journal_sha256"] or aggregate_journal)
        candidate_journal = expected_journal or aggregate_journal
        if candidate_journal != terminal_journal:
            raise RuntimeError("terminal recording journal does not match the late seal")
        export_row = self._conn.execute(
            "SELECT * FROM recording_exports WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (meeting_id, track, epoch),
        ).fetchone()
        return {
            "recording": self._recording_session_dict(existing),
            "export": (self._recording_export_dict(export_row) if export_row is not None else None),
        }

    def _seal_capture_locked(
        self,
        meeting_id: str,
        track: str,
        epoch: int,
        aggregate: Mapping[str, Any],
        interrupted: bool,
        output_relative_path: str,
        now_ms: int,
    ) -> tuple[bool, dict[str, Any]]:
        empty_recording = aggregate["chunk_count"] <= 0
        status = "failed" if empty_recording else "interrupted" if interrupted else "sealed"
        self._conn.execute(
            "UPDATE recording_sessions SET status = ?, chunk_count = ?, sample_count = ?, "
            "duration_ms = ?, file_size_bytes = ?, journal_sha256 = ?, "
            "lease_owner = NULL, lease_until_ms = NULL, "
            "output_relative_path = ?, error_class = ?, sealed_at_ms = COALESCE(sealed_at_ms, ?), "
            "updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ? "
            "AND status = 'active'",
            (
                status,
                aggregate["chunk_count"],
                aggregate["sample_count"],
                aggregate["duration_ms"],
                aggregate["file_size_bytes"],
                aggregate["journal_sha256"],
                output_relative_path,
                "no_audio_chunks" if empty_recording else None,
                now_ms,
                now_ms,
                meeting_id,
                track,
                epoch,
            ),
        )
        if interrupted:
            self._conn.execute(
                "UPDATE meetings SET state = CASE WHEN state = 'live' THEN 'interrupted' ELSE state END, "
                "revision = revision + CASE WHEN state = 'live' THEN 1 ELSE 0 END, "
                "updated_at_ms = ? WHERE id = ?",
                (now_ms, meeting_id),
            )
        row = self._conn.execute(
            "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (meeting_id, track, epoch),
        ).fetchone()
        recording = self._recording_session_dict(row)
        return empty_recording, recording

    def _publish_seal_event_locked(
        self,
        meeting_id: str,
        track: str,
        epoch: int,
        recording: Mapping[str, Any],
        aggregate: Mapping[str, Any],
        interrupted: bool,
        empty_recording: bool,
        now_ms: int,
    ) -> None:
        event_key = (
            f"recording.sealed:{track}:{epoch}:generation:"
            f"{recording['capture_generation']}:{aggregate['journal_sha256']}:"
            f"{int(interrupted)}"
        )
        if (
            self._conn.execute(
                "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                (meeting_id, event_key),
            ).fetchone()
            is None
        ):
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type=(
                    "recording.failed"
                    if empty_recording
                    else "recording.interrupted"
                    if interrupted
                    else "recording.sealed"
                ),
                aggregate_type="recording_session",
                aggregate_id=f"{track}:{epoch}",
                occurred_at_ms=now_ms,
                idempotency_key=event_key,
                payload=recording,
                correlation_id=meeting_id,
            )

    def _recording_aggregate_locked(
        self,
        meeting_id: str,
        track: str,
        epoch: int,
    ) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
            "AND status = 'committed' ORDER BY chunk_seq",
            (meeting_id, track, epoch),
        ).fetchall()
        return {
            "chunk_count": len(rows),
            "sample_count": sum(int(row["sample_count"]) for row in rows),
            "duration_ms": sum(int(row["duration_ms"]) for row in rows),
            "file_size_bytes": sum(int(row["file_size_bytes"]) for row in rows),
            "journal_sha256": audio_chunk_journal_sha256([self._audio_chunk_dict(row) for row in rows]),
        }

    def _enqueue_recording_export_locked(
        self,
        *,
        recording: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = str(recording["meeting_id"])
        track = str(recording["track"])
        epoch = int(recording["epoch"])
        chunk_count = int(recording["chunk_count"])
        sample_count = int(recording["sample_count"])
        journal_sha256 = _required(str(recording.get("journal_sha256") or ""), "journal_sha256")
        if chunk_count <= 0 or sample_count <= 0:
            raise ValueError("recording export requires committed audio")
        export_id = _stable_id("recording_export", meeting_id, track, str(epoch))
        existing = self._conn.execute(
            "SELECT * FROM recording_exports WHERE id = ?",
            (export_id,),
        ).fetchone()
        changed = existing is None or (
            int(existing["input_chunk_count"]) != chunk_count
            or int(existing["input_sample_count"]) != sample_count
            or str(existing["input_journal_sha256"] or "") != journal_sha256
            or existing["output_relative_path"] != recording["output_relative_path"]
        )
        if existing is None:
            self._insert_recording_export_locked(
                export_id=export_id, meeting_id=meeting_id, track=track, epoch=epoch, recording=recording,
                chunk_count=chunk_count, sample_count=sample_count, journal_sha256=journal_sha256,
                now_ms=now_ms,
            )
        elif changed:
            self._requeue_recording_export_locked(
                existing=existing, now_ms=now_ms, recording=recording, chunk_count=chunk_count,
                sample_count=sample_count, journal_sha256=journal_sha256, export_id=export_id,
            )
        row = self._conn.execute(
            "SELECT * FROM recording_exports WHERE id = ?",
            (export_id,),
        ).fetchone()
        export = self._recording_export_dict(row)
        if existing is None or changed:
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="recording.export.queued",
                aggregate_type="recording_export",
                aggregate_id=export_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"recording.export.queued:{track}:{epoch}:{journal_sha256}",
                payload=export,
                correlation_id=meeting_id,
            )
        return export

    def _insert_recording_export_locked(
        self,
        export_id: str,
        meeting_id: str,
        track: str,
        epoch: int,
        recording: Mapping[str, Any],
        chunk_count: int,
        sample_count: int,
        journal_sha256: str,
        now_ms: int,
    ) -> None:
        self._conn.execute(
            "INSERT INTO recording_exports ("
            "id, meeting_id, track, epoch, status, output_relative_path, "
            "input_chunk_count, input_sample_count, input_journal_sha256, attempts, max_attempts, "
            "next_attempt_at_ms, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, 0, 3, ?, ?, ?)",
            (
                export_id,
                meeting_id,
                track,
                epoch,
                recording["output_relative_path"],
                chunk_count,
                sample_count,
                journal_sha256,
                now_ms,
                now_ms,
                now_ms,
            ),
        )

    def _requeue_recording_export_locked(
        self,
        existing: sqlite3.Row,
        now_ms: int,
        recording: Mapping[str, Any],
        chunk_count: int,
        sample_count: int,
        journal_sha256: str,
        export_id: str,
    ) -> None:
        if existing["status"] == "running" and int(existing["lease_until_ms"] or 0) > now_ms:
            raise RuntimeError("recording export is already running for an older journal revision")
        self._conn.execute(
            "UPDATE recording_exports SET status = 'pending', output_relative_path = ?, "
            "input_chunk_count = ?, input_sample_count = ?, input_journal_sha256 = ?, "
            "attempts = 0, lease_owner = NULL, "
            "lease_until_ms = NULL, next_attempt_at_ms = ?, output_json = NULL, error_class = NULL, "
            "completed_at_ms = NULL, updated_at_ms = ? WHERE id = ?",
            (
                recording["output_relative_path"],
                chunk_count,
                sample_count,
                journal_sha256,
                now_ms,
                now_ms,
                export_id,
            ),
        )
