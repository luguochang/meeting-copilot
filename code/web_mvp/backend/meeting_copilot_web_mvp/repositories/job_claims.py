from __future__ import annotations

import sqlite3
from typing import Any

from .constants import INTELLIGENCE_REALTIME_BUDGET_MS, REVIEW_JOB_DEADLINE_MS
from .validation import _public_job_error_class, _required


class JobClaimsMixin:
    @staticmethod
    def _intelligence_input_coverage_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "event_seq": int(row["event_seq"]),
            "segment_id": row["segment_id"],
            "revision": int(row["revision"]),
            "status": row["status"],
            "run_id": row["run_id"],
            "failure_reason": row["failure_reason"],
            "input_transcript_seq": int(row["input_transcript_seq"]),
            "input_text_hash": row["input_text_hash"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def list_intelligence_input_coverage(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM intelligence_input_coverage WHERE meeting_id = ? "
                "ORDER BY event_seq", (meeting_id,)
            ).fetchall()
        return [self._intelligence_input_coverage_dict(row) for row in rows]

    def update_intelligence_input_coverage_for_job(
        self,
        *,
        job_id: str,
        status: str,
        now_ms: int,
        run_id: str | None = None,
        failure_reason: str | None = None,
    ) -> int:
        job_id = _required(job_id, "job_id")
        allowed = {"in_flight", "processed", "retryable_error", "terminal_error"}
        if status not in allowed:
            raise ValueError("unsupported intelligence input coverage status")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            job = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None or str(job["kind"]) != "intelligence":
                return 0
            segment_ids = self._job_evidence_segment_ids_locked(job)
            if not segment_ids:
                return 0
            placeholders = ",".join("?" for _ in segment_ids)
            params: list[Any] = [status, run_id, failure_reason, now_ms, str(job["meeting_id"]), *segment_ids]
            result = self._conn.execute(
                "UPDATE intelligence_input_coverage SET status = ?, run_id = COALESCE(?, run_id), "
                "failure_reason = ?, updated_at_ms = ? WHERE meeting_id = ? AND segment_id IN ("
                + placeholders + ") AND status NOT IN ('excluded', 'processed')",
                params,
            )
        return int(result.rowcount)

    def _job_evidence_segment_ids_locked(self, job_row: sqlite3.Row) -> list[str]:
        evidence_segment_id = str(job_row["evidence_segment_id"])
        if str(job_row["kind"]) != "intelligence":
            return [evidence_segment_id]
        paragraph = self._conn.execute(
            "SELECT paragraph_id FROM semantic_paragraph_checkpoints WHERE meeting_id = ? AND checkpoint_id = ?",
            (job_row["meeting_id"], evidence_segment_id),
        ).fetchone()
        if paragraph is None:
            return [evidence_segment_id]
        checkpoint_rows = self._conn.execute(
            "SELECT mapping.checkpoint_id FROM semantic_paragraph_checkpoints mapping "
            "JOIN transcript_segments segment ON segment.meeting_id = mapping.meeting_id "
            "AND segment.segment_id = mapping.checkpoint_id "
            "WHERE mapping.meeting_id = ? AND mapping.paragraph_id = ? "
            "AND segment.transcript_seq <= ? ORDER BY mapping.ordinal",
            (
                job_row["meeting_id"],
                paragraph["paragraph_id"],
                int(job_row["input_transcript_seq"]),
            ),
        ).fetchall()
        segment_ids = [str(row["checkpoint_id"]) for row in checkpoint_rows]
        if evidence_segment_id not in segment_ids:
            segment_ids.append(evidence_segment_id)
        return segment_ids

    def _sync_correction_status_for_job_locked(
        self,
        *,
        job_row: sqlite3.Row,
        status: str,
        now_ms: int,
        error_class: str | None = None,
    ) -> None:
        job_kind = str(job_row["kind"])
        if job_kind != "correction":
            return
        normalized_status = {
            "pending": "pending",
            "retry_wait": "pending",
            "running": "processing",
            "succeeded": ("failed_preserved_original"
                          if error_class == "correction_disabled_by_setting" else "succeeded"),
            "failed": "failed_preserved_original",
            "cancelled": "failed_preserved_original",
        }.get(status)
        if normalized_status is None:
            return
        segment_ids = self._job_evidence_segment_ids_locked(job_row)
        if status == "cancelled":
            active_rows = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
                "AND status IN ('pending', 'retry_wait', 'running')",
                (job_row["meeting_id"],),
            ).fetchall()
            active_segment_ids = {
                segment_id for row in active_rows
                for segment_id in self._job_evidence_segment_ids_locked(row)
            }
            segment_ids = [item for item in segment_ids if item not in active_segment_ids]
            if not segment_ids:
                return
        placeholders = ",".join("?" for _ in segment_ids)
        if normalized_status == "succeeded":
            # A job can succeed because its batch gate did not open, or because
            # another checkpoint in the same paragraph was corrected. Only
            # commit_transcript_revision/mark_correction_segments_no_change can
            # settle individual results. Never turn an unchecked/rejected
            # neighbour into a supposedly checked no_change result here.
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'pending', correction_updated_at_ms = ? "
                "WHERE meeting_id = ? AND segment_id IN (" + placeholders + ") "
                "AND correction_status = 'processing'",
                (now_ms, job_row["meeting_id"], *segment_ids),
            )
            self._settle_ended_correction_orphans_locked(str(job_row["meeting_id"]), now_ms)
            return
        self._update_segment_correction_jobs_locked(normalized_status, placeholders, error_class, now_ms, job_row, segment_ids)

    def _update_segment_correction_jobs_locked(
        self, normalized_status, placeholders, error_class, now_ms, job_row, segment_ids,
    ):
        terminal_guard = (
            " AND correction_status NOT IN ('changed', 'no_change')"
            if normalized_status in {"pending", "processing", "failed_preserved_original"}
            else ""
        )
        self._conn.execute(
            "UPDATE transcript_segments SET correction_status = ?, correction_error_class = ?, "
            "correction_updated_at_ms = ? WHERE meeting_id = ? AND segment_id IN ("
            + placeholders
            + ")"
            + terminal_guard,
            (
                normalized_status,
                _public_job_error_class(error_class) if normalized_status == "failed_preserved_original" else None,
                now_ms,
                job_row["meeting_id"],
                *segment_ids,
            ),
        )
        if normalized_status == "failed_preserved_original":
            self._settle_ended_correction_orphans_locked(str(job_row["meeting_id"]), now_ms)

    def claim_next_job(
        self,
        *,
        worker_id: str,
        lane: str,
        now_ms: int,
        lease_ms: int,
    ) -> dict[str, Any] | None:
        worker_id = _required(worker_id, "worker_id")
        lane = _required(lane, "lane")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")

        with self._write_transaction():
            self._recover_expired_leases_locked(now_ms)
            self._expire_jobs_before_claim_locked(lane, now_ms)
            candidate = self._next_claim_candidate_locked(lane, now_ms)
            if candidate is None:
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'running', attempts = attempts + 1, "
                "deadline_at_ms = CASE WHEN kind IN ('minutes','approach') AND error_class='ProviderRuntimeNotConfiguredDeferred' "
                "THEN ? ELSE deadline_at_ms END, "
                "lease_owner = ?, lease_until_ms = ?, error_class = NULL, "
                "job_started_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? "
                "AND status IN ('pending', 'retry_wait') "
                "AND next_attempt_at_ms <= ? "
                "AND attempts < max_attempts",
                (
                    now_ms + REVIEW_JOB_DEADLINE_MS,
                    worker_id,
                    now_ms + lease_ms,
                    now_ms,
                    now_ms,
                    candidate["id"],
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (candidate["id"],)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="running",
                now_ms=now_ms,
            )
            return self._job_dict(row)

    def _expire_jobs_before_claim_locked(self, lane, now_ms):
        if lane in {"intelligence", "pi_deep", "discussion_state"}:
            # Intelligence work is useful only inside its bounded realtime
            # window. Do not replay an old backlog when a Provider is
            # configured hours later.
            # Backfill rows created before ``deadline_at_ms`` was added so
            # legacy pending work is subject to the same cancellation
            # barrier as newly committed finals.
            self._conn.execute(
                "UPDATE jobs SET deadline_at_ms = created_at_ms + ? "
                "WHERE kind = 'intelligence' AND deadline_at_ms IS NULL",
                (INTELLIGENCE_REALTIME_BUDGET_MS,),
            )
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = 'deadline_exceeded', "
                "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
                "WHERE kind = 'intelligence' "
                "AND status IN ('pending', 'retry_wait') "
                "AND deadline_at_ms IS NOT NULL AND deadline_at_ms <= ?",
                (now_ms, now_ms, now_ms),
            )
        # Review derivations also carry a durable deadline.  Close rows
        # that expired while no consumer was available so a restart cannot
        # leave the meeting projection permanently in an active state.
        self._conn.execute(
            "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
            "lease_until_ms = NULL, error_class = 'deadline_exceeded', "
            "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
            "WHERE kind IN ('minutes', 'approach', 'index') "
            "AND status IN ('pending', 'retry_wait') "
            "AND error_class IS NOT 'ProviderRuntimeNotConfiguredDeferred' "
            "AND deadline_at_ms IS NOT NULL AND deadline_at_ms <= ?",
            (now_ms, now_ms, now_ms),
        )

    def _next_claim_candidate_locked(self, lane, now_ms):
        if lane == "discussion_state":
            kind = "intelligence"
            trigger_filter = "AND json_extract(request_context_json,'$.task_mode')='discussion_state'"
        elif lane == "pi_deep":
            kind = "intelligence"
            trigger_filter = (
                "AND trigger_type IN ('task_due', 'user_request', 'answer_ready','discussion_update') "
                "AND COALESCE(json_extract(request_context_json,'$.task_mode'),'')!='discussion_state'"
            )
        elif lane == "intelligence":
            kind = "intelligence"
            trigger_filter = (
                "AND (trigger_type IS NULL OR trigger_type NOT IN "
                "('task_due', 'user_request', 'answer_ready','discussion_update'))"
            )
        else:
            kind = lane
            trigger_filter = ""
        candidate = self._conn.execute(
            "SELECT id FROM jobs "
            "WHERE kind = ? "
            + trigger_filter + " "
            "AND status IN ('pending', 'retry_wait') "
            "AND next_attempt_at_ms <= ? "
            "AND (deadline_at_ms IS NULL OR deadline_at_ms > ? OR "
            "(kind IN ('minutes','approach') AND error_class='ProviderRuntimeNotConfiguredDeferred')) "
            "AND attempts < max_attempts "
            "ORDER BY priority DESC, next_attempt_at_ms, created_at_ms, id "
            "LIMIT 1",
            (kind, now_ms, now_ms),
        ).fetchone()
        return candidate
