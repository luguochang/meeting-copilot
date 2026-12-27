from __future__ import annotations

from typing import Any

from .validation import _required


class ImportResultsMixin:
    def complete_import_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            current = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if current is not None and current["status"] == "succeeded":
                return self._import_job_dict(current)
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = 'succeeded', stage = 'completed', "
                "progress = 100, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = NULL, error_message = NULL, completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (now_ms, now_ms, job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def fail_import_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        error_class: str,
        now_ms: int,
        error_message: str | None = None,
        retryable: bool = False,
        next_attempt_at_ms: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        normalized_error_message = str(error_message or "").strip() or None
        now_ms = max(0, int(now_ms))
        retry_at_ms = max(now_ms, int(next_attempt_at_ms or now_ms))
        with self._write_transaction():
            current = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if current is None:
                return None
            if current["status"] in {"retry_wait", "failed"}:
                if current["error_class"] == error_class and current["error_message"] == normalized_error_message:
                    return self._import_job_dict(current)
                return None
            terminal = not retryable or int(current["attempts"]) >= int(current["max_attempts"])
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = ?, next_attempt_at_ms = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = ?, error_message = ?, "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (
                    "failed" if terminal else "retry_wait",
                    retry_at_ms,
                    error_class,
                    normalized_error_message,
                    now_ms if terminal else None,
                    now_ms,
                    job_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def retry_import_job(
        self,
        *,
        job_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Start a fresh user-requested attempt without re-uploading the source."""

        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            current = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if current is None:
                return None
            if current["status"] != "failed" and not (current["status"] == "pending" and current["error_class"] == "user_deferred"):
                raise ValueError("only failed recording import jobs can be retried")
            if (
                self._conn.execute(
                    "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                    (current["meeting_id"],),
                ).fetchone()
                is not None
            ):
                return None
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = 'pending', stage = 'reading', "
                "progress = 0, attempts = 0, next_attempt_at_ms = ?, lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = NULL, error_message = NULL, "
                "completed_at_ms = NULL, updated_at_ms = ? WHERE id = ? AND status = ?",
                (now_ms, now_ms, job_id, current["status"]),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def recover_interrupted_import_jobs(self, *, now_ms: int) -> int:
        with self._write_transaction():
            return self._recover_interrupted_import_jobs_locked(max(0, int(now_ms)))

    def _recover_interrupted_import_jobs_locked(self, now_ms: int) -> int:
        rows = self._conn.execute(
            "SELECT j.*, EXISTS(SELECT 1 FROM meeting_tombstones t "
            "WHERE t.meeting_id = j.meeting_id) AS tombstoned "
            "FROM recording_import_jobs j WHERE j.status = 'running' "
            "AND j.lease_until_ms IS NOT NULL AND j.lease_until_ms <= ?",
            (now_ms,),
        ).fetchall()
        for row in rows:
            cancelled = bool(row["tombstoned"])
            terminal = cancelled or int(row["attempts"]) >= int(row["max_attempts"])
            self._conn.execute(
                "UPDATE recording_import_jobs SET status = ?, next_attempt_at_ms = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = ?, error_message = ?, "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running' "
                "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?",
                (
                    "cancelled" if cancelled else "failed" if terminal else "retry_wait",
                    now_ms,
                    "meeting_deleted" if cancelled else "lease_expired",
                    (
                        "meeting deletion cancelled the interrupted import"
                        if cancelled
                        else "the import worker lease expired before completion"
                    ),
                    now_ms if terminal else None,
                    now_ms,
                    row["id"],
                    now_ms,
                ),
            )
        return len(rows)
