from __future__ import annotations

import sqlite3
from typing import Any

from .constants import IMPORT_JOB_STAGES, JOB_STATUSES
from .projection_utils import _stable_id
from .validation import _required, _validated_import_stage


class ImportJobsMixin:
    def create_import_job(
        self,
        *,
        meeting_id: str,
        source_relative_path: str,
        original_filename: str,
        file_size_bytes: int,
        now_ms: int,
        max_attempts: int = 3,
        defer_transcription: bool = False,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        source_relative_path = _required(source_relative_path, "source_relative_path")
        original_filename = _required(original_filename, "original_filename")
        file_size_bytes = int(file_size_bytes)
        max_attempts = int(max_attempts)
        now_ms = max(0, int(now_ms))
        if file_size_bytes <= 0:
            raise ValueError("file_size_bytes must be positive")
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        job_id = _stable_id("recording_import", meeting_id)

        with self._write_transaction():
            self._require_import_meeting_locked(meeting_id)
            existing = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            if existing is not None:
                return self._check_import_identity(
                    existing=existing,
                    source_relative_path=source_relative_path,
                    original_filename=original_filename,
                    file_size_bytes=file_size_bytes,
                    max_attempts=max_attempts,
                )
            row = self._insert_import_job_locked(
                job_id=job_id,
                meeting_id=meeting_id,
                source_relative_path=source_relative_path,
                original_filename=original_filename,
                file_size_bytes=file_size_bytes,
                max_attempts=max_attempts,
                now_ms=now_ms,
                defer_transcription=defer_transcription,
            )
        return self._import_job_dict(row)

    def _require_import_meeting_locked(self, meeting_id: str) -> None:
        self._raise_if_tombstoned_locked(meeting_id)
        if (
            self._conn.execute(
                "SELECT 1 FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            is None
        ):
            raise KeyError(f"meeting not found: {meeting_id}")

    def _check_import_identity(
        self,
        existing: sqlite3.Row,
        source_relative_path: str,
        original_filename: str,
        file_size_bytes: int,
        max_attempts: int,
    ) -> dict[str, Any]:
        conflicts = [
            field
            for field, expected in (
                ("source_relative_path", source_relative_path),
                ("original_filename", original_filename),
                ("file_size_bytes", file_size_bytes),
                ("max_attempts", max_attempts),
            )
            if existing[field] != expected
        ]
        if conflicts:
            raise ValueError(
                "recording import job was retried with conflicting fields: " + ", ".join(conflicts)
            )
        return self._import_job_dict(existing)

    def _insert_import_job_locked(
        self,
        job_id: str,
        meeting_id: str,
        source_relative_path: str,
        original_filename: str,
        file_size_bytes: int,
        max_attempts: int,
        now_ms: int,
        defer_transcription: bool,
    ) -> sqlite3.Row:
        self._conn.execute(
            "INSERT INTO recording_import_jobs ("
            "id, meeting_id, status, stage, progress, source_relative_path, "
            "original_filename, file_size_bytes, attempts, max_attempts, "
            "next_attempt_at_ms, created_at_ms, updated_at_ms, error_class"
            ") VALUES (?, ?, 'pending', 'reading', 0, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
            (
                job_id,
                meeting_id,
                source_relative_path,
                original_filename,
                file_size_bytes,
                max_attempts,
                now_ms,
                now_ms,
                now_ms,
                "user_deferred" if defer_transcription else None,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM recording_import_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        return row

    def get_import_job(self, job_id: str) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"recording import job not found: {job_id}")
        return self._import_job_dict(row)

    def list_import_jobs(
        self,
        *,
        meeting_id: str | None = None,
        statuses: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            parameters.append(_required(meeting_id, "meeting_id"))
        if statuses:
            normalized_statuses = tuple(_required(status, "status") for status in statuses)
            invalid = sorted(set(normalized_statuses) - set(JOB_STATUSES))
            if invalid:
                raise ValueError(f"unsupported import job statuses: {invalid}")
            clauses.append(f"status IN ({','.join('?' for _ in normalized_statuses)})")
            parameters.extend(normalized_statuses)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_import_jobs" + where + " ORDER BY created_at_ms, id",
                parameters,
            ).fetchall()
        return [self._import_job_dict(row) for row in rows]

    def claim_import_job(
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
            self._recover_interrupted_import_jobs_locked(now_ms)
            candidate = self._conn.execute(
                "SELECT id FROM recording_import_jobs "
                "WHERE status IN ('pending', 'retry_wait') AND next_attempt_at_ms <= ? "
                "AND error_class IS NOT 'user_deferred' "
                "AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_import_jobs.meeting_id) "
                "ORDER BY next_attempt_at_ms, created_at_ms, id LIMIT 1",
                (now_ms,),
            ).fetchone()
            if candidate is None:
                return None
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = 'running', attempts = attempts + 1, "
                "lease_owner = ?, lease_until_ms = ?, error_class = NULL, error_message = NULL, "
                "completed_at_ms = NULL, updated_at_ms = ? WHERE id = ? "
                "AND status IN ('pending', 'retry_wait') AND next_attempt_at_ms <= ? "
                "AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_import_jobs.meeting_id)",
                (worker_id, now_ms + lease_ms, now_ms, candidate["id"], now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (candidate["id"],),
            ).fetchone()
        return self._import_job_dict(row)

    def update_import_job_stage(
        self,
        *,
        job_id: str,
        worker_id: str,
        stage: str,
        progress: int,
        now_ms: int,
        lease_ms: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        stage = _validated_import_stage(stage)
        progress = int(progress)
        now_ms = max(0, int(now_ms))
        if stage == "completed":
            raise ValueError("use complete_import_job to mark the completed stage")
        if not 0 <= progress < 100:
            raise ValueError("progress must be between 0 and 99 while an import job is running")
        if lease_ms is not None and int(lease_ms) <= 0:
            raise ValueError("lease_ms must be positive when provided")

        with self._write_transaction():
            if not self._check_import_progress_locked(job_id, worker_id, now_ms, stage, progress):
                return None
            renewed_until_ms = now_ms + int(lease_ms) if lease_ms is not None else None
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET stage = ?, progress = ?, "
                "lease_until_ms = CASE WHEN ? IS NULL THEN lease_until_ms ELSE ? END, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (
                    stage,
                    progress,
                    renewed_until_ms,
                    renewed_until_ms,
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

    def _check_import_progress_locked(
        self,
        job_id: str,
        worker_id: str,
        now_ms: int,
        stage: str,
        progress: int,
    ) -> bool:
        current = self._conn.execute(
            "SELECT * FROM recording_import_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        if (
            current is None
            or current["status"] != "running"
            or current["lease_owner"] != worker_id
            or int(current["lease_until_ms"] or 0) <= now_ms
        ):
            return False
        if IMPORT_JOB_STAGES.index(stage) < IMPORT_JOB_STAGES.index(str(current["stage"])):
            raise ValueError("import job stage cannot move backwards")
        if progress < int(current["progress"]):
            raise ValueError("import job progress cannot move backwards")
        return True
