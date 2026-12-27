from __future__ import annotations

import sqlite3
from typing import Any

from .constants import RETENTION_POLICY_DAYS
from .projection_utils import _json_dump, _stable_id
from .validation import (
    _required,
    _validated_deletion_scope,
    _validated_deletion_trigger,
    _validated_managed_paths,
    _validated_retention_policy,
)


class DeletionJobsMixin:
    def create_deletion_job(
        self,
        *,
        meeting_id: str,
        managed_paths: list[str],
        now_ms: int,
        deletion_scope: str = "all",
        requested_by: str = "user",
        retention_policy: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        deletion_scope = _validated_deletion_scope(deletion_scope)
        requested_by = _validated_deletion_trigger(requested_by)
        normalized_retention_policy = (
            _validated_retention_policy(retention_policy) if retention_policy is not None else None
        )
        if requested_by == "retention" and normalized_retention_policy not in RETENTION_POLICY_DAYS:
            raise ValueError("retention deletion requires an automatic retention policy")
        paths = _validated_managed_paths(
            meeting_id=meeting_id,
            deletion_scope=deletion_scope,
            managed_paths=managed_paths,
        )
        now_ms = max(0, int(now_ms))
        normalized_idempotency_key = _required(
            idempotency_key or f"meeting.delete:{deletion_scope}:{meeting_id}",
            "idempotency_key",
        )
        job_id = (
            _stable_id("delete", meeting_id)
            if deletion_scope == "all" and normalized_idempotency_key == f"meeting.delete:all:{meeting_id}"
            else _stable_id("delete", meeting_id, deletion_scope, normalized_idempotency_key)
        )
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE idempotency_key = ?",
                (normalized_idempotency_key,),
            ).fetchone()
            if existing is not None:
                return self._check_deletion_identity(
                    existing=existing,
                    meeting_id=meeting_id,
                    deletion_scope=deletion_scope,
                    requested_by=requested_by,
                    normalized_retention_policy=normalized_retention_policy,
                    paths=paths,
                )
            row = self._insert_deletion_job_locked(
                meeting_id=meeting_id,
                job_id=job_id,
                now_ms=now_ms,
                deletion_scope=deletion_scope,
                requested_by=requested_by,
                normalized_retention_policy=normalized_retention_policy,
                normalized_idempotency_key=normalized_idempotency_key,
                paths=paths,
            )
        return self._deletion_job_dict(row)

    def _check_deletion_identity(
        self,
        existing: sqlite3.Row,
        meeting_id: str,
        deletion_scope: str,
        requested_by: str,
        normalized_retention_policy: str | None,
        paths: list[str],
    ) -> dict[str, Any]:
        expected_identity = {
            "meeting_id": meeting_id,
            "deletion_scope": deletion_scope,
            "requested_by": requested_by,
            "retention_policy": normalized_retention_policy,
            "paths_json": _json_dump(paths),
        }
        conflicts = {
            field: (existing[field], value)
            for field, value in expected_identity.items()
            if existing[field] != value
        }
        if conflicts:
            raise ValueError(f"deletion idempotency key was reused with conflicting data: {conflicts}")
        return self._deletion_job_dict(existing)

    def _insert_deletion_job_locked(
        self,
        meeting_id: str,
        job_id: str,
        now_ms: int,
        deletion_scope: str,
        requested_by: str,
        normalized_retention_policy: str | None,
        normalized_idempotency_key: str,
        paths: list[str],
    ) -> sqlite3.Row:
        if deletion_scope == "all":
            self._conn.execute(
                "INSERT OR IGNORE INTO meeting_tombstones ("
                "meeting_id, deletion_job_id, created_at_ms) VALUES (?, ?, ?)",
                (meeting_id, job_id, now_ms),
            )
        self._conn.execute(
            "INSERT INTO deletion_jobs ("
            "id, meeting_id, deletion_scope, requested_by, retention_policy, "
            "idempotency_key, status, paths_json, attempts, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, 0, ?, ?)",
            (
                job_id,
                meeting_id,
                deletion_scope,
                requested_by,
                normalized_retention_policy,
                normalized_idempotency_key,
                _json_dump(paths),
                now_ms,
                now_ms,
            ),
        )
        self._append_governance_audit_locked(
            event_type="data_deletion.requested",
            meeting_id=meeting_id,
            deletion_job_id=job_id,
            deletion_scope=deletion_scope,
            requested_by=requested_by,
            retention_policy=normalized_retention_policy,
            occurred_at_ms=now_ms,
            idempotency_key=f"data_deletion.requested:{normalized_idempotency_key}",
            payload={"managed_path_count": len(paths)},
        )
        row = self._conn.execute(
            "SELECT * FROM deletion_jobs WHERE id = ?",
            (job_id,),
        ).fetchone()
        return row

    def list_deletion_jobs(
        self,
        *,
        statuses: tuple[str, ...] | None = None,
        deletion_scopes: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if statuses:
            normalized = tuple(_required(status, "status") for status in statuses)
            invalid = sorted(set(normalized) - {"pending", "running", "completed", "failed"})
            if invalid:
                raise ValueError(f"unsupported deletion job statuses: {invalid}")
            clauses.append(f"status IN ({','.join('?' for _ in normalized)})")
            parameters.extend(normalized)
        if deletion_scopes:
            normalized_scopes = tuple(_validated_deletion_scope(scope) for scope in deletion_scopes)
            clauses.append(f"deletion_scope IN ({','.join('?' for _ in normalized_scopes)})")
            parameters.extend(normalized_scopes)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM deletion_jobs" + where + " ORDER BY created_at_ms, id",
                parameters,
            ).fetchall()
        return [self._deletion_job_dict(row) for row in rows]

    def get_deletion_job(self, job_id: str) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"deletion job not found: {job_id}")
        return self._deletion_job_dict(row)

    def mark_deletion_running(self, *, job_id: str, now_ms: int) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"deletion job not found: {job_id}")
            if existing["status"] in {"running", "completed"}:
                return self._deletion_job_dict(existing)
            result = self._conn.execute(
                "UPDATE deletion_jobs SET status = 'running', attempts = attempts + 1, "
                "updated_at_ms = ?, error_class = NULL WHERE id = ? "
                "AND status IN ('pending', 'failed')",
                (now_ms, job_id),
            )
            if result.rowcount != 1:
                raise KeyError(f"deletion job is not runnable: {job_id}")
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            self._append_governance_audit_locked(
                event_type="data_deletion.started",
                meeting_id=str(row["meeting_id"]),
                deletion_job_id=job_id,
                deletion_scope=str(row["deletion_scope"]),
                requested_by=str(row["requested_by"]),
                retention_policy=row["retention_policy"],
                occurred_at_ms=now_ms,
                idempotency_key=f"data_deletion.started:{job_id}:{int(row['attempts'])}",
                payload={"attempt": int(row["attempts"])},
            )
        return self._deletion_job_dict(row)

    def fail_deletion_job(
        self,
        *,
        job_id: str,
        error_class: str,
        now_ms: int,
    ) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"deletion job not found: {job_id}")
            if existing["status"] == "completed":
                return self._deletion_job_dict(existing)
            self._conn.execute(
                "UPDATE deletion_jobs SET status = 'failed', error_class = ?, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running'",
                (error_class, now_ms, job_id),
            )
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row["status"] == "failed":
                self._append_governance_audit_locked(
                    event_type="data_deletion.failed",
                    meeting_id=str(row["meeting_id"]),
                    deletion_job_id=job_id,
                    deletion_scope=str(row["deletion_scope"]),
                    requested_by=str(row["requested_by"]),
                    retention_policy=row["retention_policy"],
                    occurred_at_ms=now_ms,
                    idempotency_key=f"data_deletion.failed:{job_id}:{int(row['attempts'])}",
                    payload={"attempt": int(row["attempts"]), "error_class": error_class},
                )
        return self._deletion_job_dict(row)
