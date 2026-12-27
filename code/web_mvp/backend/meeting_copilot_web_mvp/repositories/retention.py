from __future__ import annotations

import sqlite3
from typing import Any

from .constants import DEFAULT_RETENTION_POLICY, MIN_RETENTION_RUN_INTERVAL_MS, RETENTION_POLICY_DAYS
from .projection_utils import _stable_id
from .validation import _required, _validated_deletion_trigger, _validated_retention_policy


class RetentionMixin:
    def get_data_governance_settings(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT retention_policy, updated_at_ms FROM data_governance_settings WHERE id = 1"
            ).fetchone()
        if row is None:
            return {"retention_policy": DEFAULT_RETENTION_POLICY, "updated_at_ms": 0}
        return {
            "retention_policy": str(row["retention_policy"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def get_retention_policy(self) -> str:
        return str(self.get_data_governance_settings()["retention_policy"])

    def set_retention_policy(
        self,
        *,
        retention_policy: str,
        now_ms: int,
        requested_by: str = "user",
    ) -> dict[str, Any]:
        retention_policy = _validated_retention_policy(retention_policy)
        requested_by = _validated_deletion_trigger(requested_by)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT retention_policy, updated_at_ms FROM data_governance_settings WHERE id = 1"
            ).fetchone()
            previous_policy = str(row["retention_policy"]) if row is not None else DEFAULT_RETENTION_POLICY
            if previous_policy == retention_policy:
                return {
                    "retention_policy": retention_policy,
                    "updated_at_ms": int(row["updated_at_ms"]) if row is not None else 0,
                    "updated": False,
                }
            self._conn.execute(
                "INSERT INTO data_governance_settings (id, retention_policy, updated_at_ms) "
                "VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "retention_policy = excluded.retention_policy, "
                "updated_at_ms = excluded.updated_at_ms",
                (retention_policy, now_ms),
            )
            self._append_governance_audit_locked(
                event_type="retention_policy.updated",
                requested_by=requested_by,
                retention_policy=retention_policy,
                occurred_at_ms=now_ms,
                idempotency_key=(f"retention_policy.updated:{previous_policy}:{retention_policy}:{now_ms}"),
                payload={
                    "previous_policy": previous_policy,
                    "retention_policy": retention_policy,
                },
            )
        return {
            "retention_policy": retention_policy,
            "updated_at_ms": now_ms,
            "updated": True,
        }

    def list_data_governance_audit_events(
        self,
        *,
        meeting_id: str | None = None,
        deletion_job_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        limit = int(limit)
        if not 1 <= limit <= 1_000:
            raise ValueError("limit must be between 1 and 1000")
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            parameters.append(_required(meeting_id, "meeting_id"))
        if deletion_job_id is not None:
            clauses.append("deletion_job_id = ?")
            parameters.append(_required(deletion_job_id, "deletion_job_id"))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        parameters.append(limit)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM data_governance_audit_events" + where + " ORDER BY occurred_at_ms, rowid LIMIT ?",
                parameters,
            ).fetchall()
        return [self._data_governance_audit_dict(row) for row in rows]

    def list_meetings_due_for_retention(
        self,
        *,
        retention_policy: str,
        now_ms: int,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        retention_policy = _validated_retention_policy(retention_policy)
        if retention_policy not in RETENTION_POLICY_DAYS:
            return []
        now_ms = max(0, int(now_ms))
        limit = int(limit)
        if not 1 <= limit <= 5_000:
            raise ValueError("limit must be between 1 and 5000")
        cutoff_at_ms = now_ms - RETENTION_POLICY_DAYS[retention_policy] * 24 * 60 * 60 * 1_000
        with self._lock:
            rows = self._conn.execute(
                "SELECT *, COALESCE(ended_at_ms, updated_at_ms, created_at_ms) AS retention_anchor_ms "
                "FROM meetings WHERE state IN ('ended', 'interrupted') "
                "AND COALESCE(ended_at_ms, updated_at_ms, created_at_ms) <= ? "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t WHERE t.meeting_id = meetings.id) "
                "ORDER BY retention_anchor_ms, id LIMIT ?",
                (cutoff_at_ms, limit),
            ).fetchall()
        return [
            {
                **self._meeting_dict(row),
                "retention_anchor_ms": int(row["retention_anchor_ms"]),
                "retention_cutoff_ms": cutoff_at_ms,
            }
            for row in rows
        ]

    def claim_retention_run(self, *, now_ms: int) -> dict[str, Any]:
        """Claim one real retention pass, with a hard 24-hour persisted cadence."""

        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            settings = self._conn.execute(
                "SELECT retention_policy FROM data_governance_settings WHERE id = 1"
            ).fetchone()
            retention_policy = str(settings["retention_policy"] if settings is not None else DEFAULT_RETENTION_POLICY)
            if retention_policy not in RETENTION_POLICY_DAYS:
                return {
                    "claimed": False,
                    "reason": "automatic_retention_disabled",
                    "retention_policy": retention_policy,
                }
            latest = self._conn.execute(
                "SELECT * FROM retention_runs ORDER BY created_at_ms DESC, id DESC LIMIT 1"
            ).fetchone()
            if latest is not None:
                elapsed_ms = now_ms - int(latest["created_at_ms"])
                if elapsed_ms < MIN_RETENTION_RUN_INTERVAL_MS:
                    return {
                        "claimed": False,
                        "reason": (
                            "already_running" if latest["status"] == "running" else "minimum_interval_not_elapsed"
                        ),
                        "retention_policy": retention_policy,
                        "next_run_at_ms": int(latest["created_at_ms"]) + MIN_RETENTION_RUN_INTERVAL_MS,
                        "last_run": self._retention_run_dict(latest),
                    }
                if latest["status"] == "running":
                    self._conn.execute(
                        "UPDATE retention_runs SET status = 'failed', error_count = MAX(error_count, 1), "
                        "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running'",
                        (now_ms, now_ms, latest["id"]),
                    )
                    self._append_governance_audit_locked(
                        event_type="retention_run.expired",
                        requested_by="retention",
                        retention_policy=str(latest["retention_policy"]),
                        occurred_at_ms=now_ms,
                        idempotency_key=f"retention_run.expired:{latest['id']}",
                        payload={"run_id": str(latest["id"])},
                    )
            row = self._insert_retention_run_locked(retention_policy, now_ms)
        return {"claimed": True, "run": self._retention_run_dict(row)}

    def complete_retention_run(
        self,
        *,
        run_id: str,
        candidate_count: int,
        deletion_job_count: int,
        error_count: int,
        now_ms: int,
    ) -> dict[str, Any]:
        run_id = _required(run_id, "run_id")
        candidate_count = max(0, int(candidate_count))
        deletion_job_count = max(0, int(deletion_job_count))
        error_count = max(0, int(error_count))
        now_ms = max(0, int(now_ms))
        status = "failed" if error_count else "completed"
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM retention_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"retention run not found: {run_id}")
            if existing["status"] in {"completed", "failed"}:
                return self._retention_run_dict(existing)
            self._conn.execute(
                "UPDATE retention_runs SET status = ?, candidate_count = ?, "
                "deletion_job_count = ?, error_count = ?, completed_at_ms = ?, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running'",
                (
                    status,
                    candidate_count,
                    deletion_job_count,
                    error_count,
                    now_ms,
                    now_ms,
                    run_id,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM retention_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            self._append_governance_audit_locked(
                event_type=f"retention_run.{status}",
                requested_by="retention",
                retention_policy=str(row["retention_policy"]),
                occurred_at_ms=now_ms,
                idempotency_key=f"retention_run.{status}:{run_id}",
                payload={
                    "run_id": run_id,
                    "candidate_count": candidate_count,
                    "deletion_job_count": deletion_job_count,
                    "error_count": error_count,
                },
            )
        return self._retention_run_dict(row)

    def _insert_retention_run_locked(self, retention_policy: str, now_ms: int) -> sqlite3.Row:
        cutoff_at_ms = now_ms - RETENTION_POLICY_DAYS[retention_policy] * 24 * 60 * 60 * 1_000
        run_id = _stable_id(
            "retention_run",
            retention_policy,
            str(now_ms // MIN_RETENTION_RUN_INTERVAL_MS),
        )
        self._conn.execute(
            "INSERT INTO retention_runs ("
            "id, retention_policy, status, cutoff_at_ms, candidate_count, "
            "deletion_job_count, error_count, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, 'running', ?, 0, 0, 0, ?, ?)",
            (run_id, retention_policy, cutoff_at_ms, now_ms, now_ms),
        )
        self._append_governance_audit_locked(
            event_type="retention_run.started",
            requested_by="retention",
            retention_policy=retention_policy,
            occurred_at_ms=now_ms,
            idempotency_key=f"retention_run.started:{run_id}",
            payload={"run_id": run_id, "cutoff_at_ms": cutoff_at_ms},
        )
        row = self._conn.execute(
            "SELECT * FROM retention_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        return row
