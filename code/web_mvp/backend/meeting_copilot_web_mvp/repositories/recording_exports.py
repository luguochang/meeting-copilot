from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from ..audio_assets import resolve_realtime_recording_layout
from .projection_utils import _json_dump
from .validation import _required


class RecordingExportsMixin:
    def claim_next_recording_export(
        self,
        *,
        worker_id: str,
        now_ms: int,
        lease_ms: int,
    ) -> dict[str, Any] | None:
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._write_transaction():
            self._recover_expired_recording_export_leases_locked(now_ms)
            candidate = self._conn.execute(
                "SELECT id FROM recording_exports "
                "WHERE status IN ('pending', 'retry_wait') AND next_attempt_at_ms <= ? "
                "AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_exports.meeting_id) "
                "ORDER BY next_attempt_at_ms, created_at_ms, id LIMIT 1",
                (now_ms,),
            ).fetchone()
            if candidate is None:
                return None
            result = self._conn.execute(
                "UPDATE recording_exports SET status = 'running', attempts = attempts + 1, "
                "lease_owner = ?, lease_until_ms = ?, error_class = NULL, updated_at_ms = ? "
                "WHERE id = ? AND status IN ('pending', 'retry_wait') "
                "AND next_attempt_at_ms <= ? AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_exports.meeting_id)",
                (worker_id, now_ms + lease_ms, now_ms, candidate["id"], now_ms),
            )
            if result.rowcount != 1:
                return None
            self._conn.execute(
                "UPDATE recording_sessions SET status = 'exporting', updated_at_ms = ? "
                "WHERE (meeting_id, track, epoch) = ("
                "SELECT meeting_id, track, epoch FROM recording_exports WHERE id = ?)",
                (now_ms, candidate["id"]),
            )
            row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (candidate["id"],),
            ).fetchone()
        return self._recording_export_dict(row)

    def heartbeat_recording_export(
        self,
        *,
        export_id: str,
        worker_id: str,
        now_ms: int,
        lease_ms: int,
    ) -> bool:
        export_id = _required(export_id, "export_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE recording_exports SET lease_until_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (now_ms + lease_ms, now_ms, export_id, worker_id, now_ms),
            )
        return result.rowcount == 1

    def complete_recording_export(
        self,
        *,
        export_id: str,
        worker_id: str,
        output: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any] | None:
        export_id = _required(export_id, "export_id")
        worker_id = _required(worker_id, "worker_id")
        output_sha256 = _required(str(output.get("sha256") or ""), "output.sha256")
        output_file_size_bytes = int(output.get("file_size_bytes") or 0)
        if output_file_size_bytes <= 0:
            raise ValueError("output.file_size_bytes must be positive")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE recording_exports SET status = 'succeeded', output_json = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = NULL, "
                "completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (_json_dump(output), now_ms, now_ms, export_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            export_row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (export_id,),
            ).fetchone()
            self._publish_export_result_locked(
                output=output, export_row=export_row, export_id=export_id, output_sha256=output_sha256,
                output_file_size_bytes=output_file_size_bytes, now_ms=now_ms,
            )
            completed_row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (export_id,),
            ).fetchone()
        return self._recording_export_dict(completed_row)

    def retry_failed_recording_export(
        self, *, export_id: str, expected_journal_sha256: str, now_ms: int,
    ) -> dict[str, Any]:
        """Explicitly retry one failed immutable journal, retaining the failure audit."""
        export_id = _required(export_id, "export_id")
        expected_journal_sha256 = _required(expected_journal_sha256, "expected_journal_sha256")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            job = self._conn.execute("SELECT * FROM recording_exports WHERE id = ?", (export_id,)).fetchone()
            if job is None:
                raise KeyError("recording export not found")
            self._raise_if_tombstoned_locked(str(job["meeting_id"]))
            if job["status"] != "failed":
                raise RuntimeError("only a failed recording export can be explicitly retried")
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (job["meeting_id"], job["track"], int(job["epoch"])),
            ).fetchone()
            if row is None or row["status"] != "failed":
                raise RuntimeError("recording capture changed after its export failure")
            aggregate = self._recording_aggregate_locked(str(job["meeting_id"]), str(job["track"]), int(job["epoch"]))
            if (expected_journal_sha256 != job["input_journal_sha256"]
                    or aggregate["journal_sha256"] != expected_journal_sha256
                    or aggregate["chunk_count"] != int(job["input_chunk_count"])
                    or aggregate["sample_count"] != int(job["input_sample_count"])):
                raise ValueError("recording journal changed before explicit retry")
            chunks = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
                "AND status = 'committed' ORDER BY chunk_seq",
                (job["meeting_id"], job["track"], int(job["epoch"])),
            ).fetchall()
            layout = resolve_realtime_recording_layout(
                recording=self._recording_session_dict(row), chunks=[self._audio_chunk_dict(chunk) for chunk in chunks],
            )
            self._conn.execute(
                "UPDATE recording_exports SET status = 'pending', attempts = 0, lease_owner = NULL, "
                "lease_until_ms = NULL, next_attempt_at_ms = ?, completed_at_ms = NULL, error_class = NULL, "
                "output_json = NULL, output_relative_path = ?, updated_at_ms = ? WHERE id = ?",
                (now_ms, layout["output_relative_path"], now_ms, export_id),
            )
            self._conn.execute(
                "UPDATE recording_sessions SET status = 'sealed', error_class = NULL, output_relative_path = ?, "
                "completed_at_ms = NULL, updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (layout["output_relative_path"], now_ms, job["meeting_id"], job["track"], int(job["epoch"])),
            )
            self._append_event_locked(
                meeting_id=str(job["meeting_id"]), event_type="recording.export.retry_requested",
                aggregate_type="recording_export", aggregate_id=export_id, occurred_at_ms=now_ms,
                idempotency_key=f"recording.export.retry_requested:{export_id}:{now_ms}",
                payload={"export_id": export_id, "previous_error_class": job["error_class"],
                         "previous_attempts": int(job["attempts"]), "journal_sha256": expected_journal_sha256,
                         "output_relative_path": layout["output_relative_path"]},
                correlation_id=str(job["meeting_id"]),
            )
            pending = self._conn.execute("SELECT * FROM recording_exports WHERE id = ?", (export_id,)).fetchone()
        return self._recording_export_dict(pending)

    def retry_recording_export(
        self,
        *,
        export_id: str,
        worker_id: str,
        error_class: str,
        next_attempt_at_ms: int,
        now_ms: int,
    ) -> dict[str, Any] | None:
        export_id = _required(export_id, "export_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        next_attempt_at_ms = max(now_ms, int(next_attempt_at_ms))
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE recording_exports SET "
                "status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'retry_wait' END, "
                "next_attempt_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = ?, completed_at_ms = CASE WHEN attempts >= max_attempts THEN ? ELSE NULL END, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (
                    next_attempt_at_ms,
                    error_class,
                    now_ms,
                    now_ms,
                    export_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (export_id,),
            ).fetchone()
            self._conn.execute(
                "UPDATE recording_sessions SET status = ?, error_class = ?, updated_at_ms = ? "
                "WHERE (meeting_id, track, epoch) = (?, ?, ?)",
                (
                    "failed" if row["status"] == "failed" else "sealed",
                    error_class,
                    now_ms,
                    row["meeting_id"],
                    row["track"],
                    int(row["epoch"]),
                ),
            )
        return self._recording_export_dict(row)

    def recover_expired_recording_export_leases(self, *, now_ms: int) -> int:
        with self._write_transaction():
            return self._recover_expired_recording_export_leases_locked(max(0, int(now_ms)))

    def _recover_expired_recording_export_leases_locked(self, now_ms: int) -> int:
        rows = self._conn.execute(
            "SELECT * FROM recording_exports WHERE status = 'running' "
            "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?",
            (now_ms,),
        ).fetchall()
        for row in rows:
            terminal = int(row["attempts"]) >= int(row["max_attempts"])
            self._conn.execute(
                "UPDATE recording_exports SET status = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "next_attempt_at_ms = ?, error_class = 'lease_expired', "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running'",
                (
                    "failed" if terminal else "retry_wait",
                    now_ms,
                    now_ms if terminal else None,
                    now_ms,
                    row["id"],
                ),
            )
            self._conn.execute(
                "UPDATE recording_sessions SET status = ?, error_class = 'lease_expired', updated_at_ms = ? "
                "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (
                    "failed" if terminal else "sealed",
                    now_ms,
                    row["meeting_id"],
                    row["track"],
                    int(row["epoch"]),
                ),
            )
        return len(rows)

    def _publish_export_result_locked(
        self,
        output: Mapping[str, Any],
        export_row: sqlite3.Row,
        export_id: str,
        output_sha256: str,
        output_file_size_bytes: int,
        now_ms: int,
    ) -> None:
        output_relative_path = str(output.get("relative_path") or export_row["output_relative_path"])
        if output.get("relative_path") is not None:
            chunk_rows = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
                "AND status = 'committed' ORDER BY chunk_seq",
                (export_row["meeting_id"], export_row["track"], int(export_row["epoch"])),
            ).fetchall()
            layout = resolve_realtime_recording_layout(
                recording=dict(export_row), chunks=[self._audio_chunk_dict(chunk) for chunk in chunk_rows],
            )
            if output_relative_path != layout["output_relative_path"]:
                raise ValueError("recording export output does not match its journal layout")
            self._conn.execute(
                "UPDATE recording_exports SET output_relative_path = ? WHERE id = ?",
                (output_relative_path, export_id),
            )
        self._conn.execute(
            "UPDATE recording_sessions SET status = 'ready', output_relative_path = ?, output_sha256 = ?, "
            "output_file_size_bytes = ?, error_class = NULL, completed_at_ms = ?, "
            "updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (
                output_relative_path,
                output_sha256,
                output_file_size_bytes,
                now_ms,
                now_ms,
                export_row["meeting_id"],
                export_row["track"],
                int(export_row["epoch"]),
            ),
        )
        recording_row = self._conn.execute(
            "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (export_row["meeting_id"], export_row["track"], int(export_row["epoch"])),
        ).fetchone()
        recording = self._recording_session_dict(recording_row)
        self._append_event_locked(
            meeting_id=str(export_row["meeting_id"]),
            event_type="recording.export.ready",
            aggregate_type="recording_export",
            aggregate_id=export_id,
            occurred_at_ms=now_ms,
            idempotency_key=(f"recording.export.ready:{export_id}:{export_row['input_journal_sha256']}"),
            payload={"recording": recording, "output": dict(output)},
            correlation_id=str(export_row["meeting_id"]),
        )
