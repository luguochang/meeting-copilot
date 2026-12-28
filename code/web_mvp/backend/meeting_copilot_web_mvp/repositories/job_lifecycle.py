from __future__ import annotations

import json
from typing import Any, Mapping

from ..discussion_state_diagnostics import sanitize_state_failure_output
from .errors import JobLeaseLostError
from .projection_utils import _json_dump
from .validation import _public_job_error_class, _required


class JobLifecycleMixin:
    def heartbeat_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        lease_ms: int,
    ) -> bool:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE jobs SET lease_until_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (now_ms + lease_ms, now_ms, job_id, worker_id, now_ms),
            )
        return result.rowcount == 1

    def complete_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        output: Mapping[str, Any] | list[Any] | str | int | float | bool | None,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'succeeded', output_json = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = NULL, "
                "completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (_json_dump(output), now_ms, now_ms, job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            correction_outcome = output.get("status") if isinstance(output, Mapping) else None
            correction_skipped = (
                row["kind"] == "correction"
                and isinstance(correction_outcome, Mapping)
                and correction_outcome.get("status") == "disabled_by_setting"
            )
            # Keep unchecked text provisional and record why no model was called.
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="succeeded",
                now_ms=now_ms,
                error_class="correction_disabled_by_setting" if correction_skipped else None,
            )
        return self._job_dict(row)

    def cancel_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        error_class: str = "evidence_superseded",
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _public_job_error_class(_required(error_class, "error_class"))
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = ?, completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (error_class, now_ms, now_ms, job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="cancelled",
                now_ms=now_ms,
                error_class=error_class,
            )
            if str(row["kind"]) == "answer" and error_class == "evidence_superseded":
                self._supersede_answer_drafts_locked(
                    job_ids=(str(row["id"]),),
                    replacement_job_id=None,
                    now_ms=now_ms,
                )
        return self._job_dict(row)

    def retry_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        next_attempt_at_ms: int,
        error_class: str,
        failure_output: Mapping[str, Any] | None = None,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        next_attempt_at_ms = max(now_ms, int(next_attempt_at_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            safe_output = (self._safe_state_failure_output(row, error_class, failure_output)
                if row is not None and row["attempts"] >= row["max_attempts"] else None)
            result = self._conn.execute(
                "UPDATE jobs SET "
                "status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'retry_wait' END, "
                "next_attempt_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = ?, completed_at_ms = CASE "
                "WHEN attempts >= max_attempts THEN ? ELSE NULL END, updated_at_ms = ?, "
                "output_json = COALESCE(?, output_json) "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (
                    next_attempt_at_ms,
                    error_class,
                    now_ms,
                    now_ms,
                    json.dumps(safe_output, ensure_ascii=False) if safe_output is not None else None,
                    job_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status=str(row["status"]),
                now_ms=now_ms,
                error_class=row["error_class"],
            )
            self._reject_failed_suggestion_drafts_locked(job_row=row, now_ms=now_ms)
        return self._job_dict(row)

    @staticmethod
    def _safe_state_failure_output(row, error_class: str, failure_output: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if row is None or row["kind"] != "intelligence":
            return None
        context = json.loads(row["request_context_json"] or "{}")
        if context.get("task_mode") != "discussion_state":
            return None
        safe = sanitize_state_failure_output(failure_output)
        if safe is None:
            return None
        category = safe["failure_diagnostics"]["category"]
        if error_class.startswith("intelligence_validation_"):
            return safe if error_class == "intelligence_validation_" + category else None
        return safe if category == "unclassified" else None

    def defer_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        next_attempt_at_ms: int,
        error_class: str,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _public_job_error_class(_required(error_class, "error_class"))
        now_ms = max(0, int(now_ms))
        next_attempt_at_ms = max(now_ms, int(next_attempt_at_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'retry_wait', "
                "attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END, "
                "next_attempt_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = ?, completed_at_ms = NULL, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (
                    next_attempt_at_ms,
                    error_class,
                    now_ms,
                    job_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status=str(row["status"]),
                now_ms=now_ms,
                error_class=row["error_class"],
            )
        return self._job_dict(row)

    def fail_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        error_class: str,
        failure_output: Mapping[str, Any] | None = None,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            safe_output = self._safe_state_failure_output(row, error_class, failure_output)
            result = self._conn.execute(
                "UPDATE jobs SET status = 'failed', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = ?, completed_at_ms = ?, "
                "updated_at_ms = ?, output_json = COALESCE(?, output_json) WHERE id = ? AND status = 'running' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (error_class, now_ms, now_ms, json.dumps(safe_output, ensure_ascii=False) if safe_output is not None else None,
                 job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="failed",
                now_ms=now_ms,
                error_class=error_class,
            )
            self._reject_failed_suggestion_drafts_locked(job_row=row, now_ms=now_ms)
        return self._job_dict(row)

    def _job_attempt_matches_locked(self, job_id: str, expected_attempt: int | None) -> bool:
        if expected_attempt is None:
            return True
        if type(expected_attempt) is not int or expected_attempt < 1:
            return False
        row = self._conn.execute("SELECT attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return row is not None and int(row["attempts"]) == expected_attempt

    def recover_expired_leases(self, *, now_ms: int) -> int:
        with self._write_transaction():
            return self._recover_expired_leases_locked(max(0, int(now_ms)))

    def _assert_job_lease_locked(
        self,
        *,
        job_id: str,
        lease_owner: str | None,
        now_ms: int,
    ) -> None:
        row = self._conn.execute(
            "SELECT status, lease_owner, lease_until_ms FROM jobs WHERE id = ?",
            (_required(job_id, "job_id"),),
        ).fetchone()
        if (
            row is None
            or row["status"] != "running"
            or row["lease_owner"] != str(lease_owner or "").strip()
            or int(row["lease_until_ms"] or 0) <= max(0, int(now_ms))
        ):
            raise JobLeaseLostError(f"job lease is no longer active: {job_id}")

    def _recover_expired_leases_locked(self, now_ms: int) -> int:
        expired_jobs = self._conn.execute(
            "SELECT id FROM jobs WHERE status = 'running' AND lease_until_ms <= ?",
            (now_ms,),
        ).fetchall()
        result = self._conn.execute(
            "UPDATE jobs SET "
            "status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'retry_wait' END, "
            "next_attempt_at_ms = CASE WHEN attempts >= max_attempts "
            "THEN next_attempt_at_ms ELSE ? END, "
            "lease_owner = NULL, lease_until_ms = NULL, error_class = 'lease_expired', "
            "completed_at_ms = CASE WHEN attempts >= max_attempts THEN ? ELSE NULL END, "
            "updated_at_ms = ? "
            "WHERE status = 'running' AND lease_until_ms <= ?",
            (now_ms, now_ms, now_ms, now_ms),
        )
        for expired_job in expired_jobs:
            job_row = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ?",
                (expired_job["id"],),
            ).fetchone()
            if job_row is not None:
                self._sync_correction_status_for_job_locked(
                    job_row=job_row,
                    status=str(job_row["status"]),
                    now_ms=now_ms,
                    error_class=job_row["error_class"],
                )
                self._reject_failed_suggestion_drafts_locked(job_row=job_row, now_ms=now_ms)
        return int(result.rowcount)
