from __future__ import annotations

import re
from typing import Any, Mapping

from .projection_utils import _json_dump
from .validation import _required


class CorrectionReconciliationMixin:

    def list_jobs(
        self,
        *,
        meeting_id: str | None = None,
        lane: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            parameters.append(_required(meeting_id, "meeting_id"))
        if lane is not None:
            clauses.append("kind = ?")
            parameters.append(_required(lane, "lane"))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs" + where + " ORDER BY input_transcript_seq, priority DESC, created_at_ms, "
                "CASE WHEN kind IN ('minutes','approach','index') THEN rowid END, id",
                parameters,
            ).fetchall()
        return [self._job_dict(row) for row in rows]

    def reconcile_terminal_correction_batch(
        self,
        *,
        meeting_id: str,
        batch_id: str,
        error_class: str,
        expected_evidence_hashes: Mapping[str, str],
        completed_at_ms: int,
        causation_job_id: str,
        expected_lease_owner: str | None,
        now_ms: int,
    ) -> dict[str, Any]:
        """Settle exact failed batch evidence, without charging other jobs an attempt.

        A correction batch can contain later finals than its durable job anchor.
        Only frozen original hashes can settle those targets. The current worker
        retains its lease so the executor still owns its terminal transition.
        """
        meeting_id = _required(meeting_id, "meeting_id")
        batch_id = _required(batch_id, "batch_id")
        causation_job_id = _required(causation_job_id, "causation_job_id")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", batch_id):
            raise ValueError("unsafe correction batch id")
        if error_class not in {
            "provider_timeout", "provider_transport", "provider_502",
            "realtime_correction_provider_failed",
            "correction_usage_record_failed", "correction_terminology_changed_after_response",
            "correction_post_response_failed",
        }:
            raise ValueError("unsupported terminal correction provider failure")
        completed_at_ms = max(0, int(completed_at_ms))
        now_ms = max(0, int(now_ms))
        hashes = {str(segment_id): str(evidence_hash)
                  for segment_id, evidence_hash in expected_evidence_hashes.items()
                  if re.fullmatch(r"[0-9a-f]{64}", str(evidence_hash))}
        result = {
            "segment_ids": [], "settled_job_count": 0, "batch_id": batch_id,
            "error_class": error_class, "failure_provenance": "shared_correction_batch",
        }
        if not hashes:
            return result
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if not self._can_reconcile_correction_batch_locked(meeting_id, causation_job_id, completed_at_ms, now_ms, expected_lease_owner):
                return result
            self._settle_shared_correction_segments_locked(
                hashes, meeting_id, causation_job_id, completed_at_ms, error_class, now_ms, result, batch_id,
            )
        result["segment_ids"].sort()
        return result

    def _settle_shared_correction_segments_locked(
        self, hashes, meeting_id, causation_job_id, completed_at_ms, error_class, now_ms, result, batch_id,
    ):
        for segment_id, evidence_hash in hashes.items():
            row = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ? "
                "AND revision = 1 AND evidence_hash = ? "
                "AND correction_status IN ('pending','processing','failed_preserved_original')",
                (meeting_id, segment_id, evidence_hash),
            ).fetchone()
            if row is None:
                continue
            newer_repair = self._conn.execute(
                "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
                "AND evidence_segment_id = ? AND id != ? "
                "AND status IN ('pending','retry_wait','running') AND created_at_ms > ? LIMIT 1",
                (meeting_id, segment_id, causation_job_id, completed_at_ms),
            ).fetchone()
            if newer_repair is not None:
                continue
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'failed_preserved_original', "
                "correction_error_class = ?, correction_updated_at_ms = ? "
                "WHERE meeting_id = ? AND segment_id = ? AND revision = 1 AND evidence_hash = ?",
                (error_class, now_ms, meeting_id, segment_id, evidence_hash),
            )
            result["segment_ids"].append(segment_id)
            shared_output = {
                "schema_version": "v2_correction_shared_batch_failure.v1",
                "called": False, "provider_attempt_count": 0,
                "failure_provenance": "shared_correction_batch",
                "batch_id": batch_id, "error_class": error_class,
                "segment_id": segment_id, "evidence_hash": evidence_hash,
                "source_completed_at_ms": completed_at_ms, "usage_known": False,
            }
            settled = self._conn.execute(
                "UPDATE jobs SET status = 'failed', error_class = ?, output_json = ?, "
                "completed_at_ms = ?, updated_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL "
                "WHERE meeting_id = ? AND kind = 'correction' AND id != ? "
                "AND evidence_segment_id = ? AND evidence_hash = ? "
                "AND status IN ('pending','retry_wait') AND created_at_ms <= ?",
                (error_class, _json_dump(shared_output), now_ms, now_ms,
                 meeting_id, causation_job_id, segment_id, evidence_hash, completed_at_ms),
            )
            result["settled_job_count"] += int(settled.rowcount)

    def _can_reconcile_correction_batch_locked(
        self, meeting_id, causation_job_id, completed_at_ms, now_ms, expected_lease_owner,
    ):
        current = self._conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'correction'",
            (causation_job_id, meeting_id),
        ).fetchone()
        if (current is None or int(current["created_at_ms"]) > completed_at_ms
            or completed_at_ms > now_ms):
            return False
        if expected_lease_owner:
            if (current["status"] != "running"
                or current["lease_owner"] != expected_lease_owner
                or int(current["lease_until_ms"] or 0) <= now_ms):
                return False
        elif current["status"] not in {"pending", "retry_wait"}:
            # Retain the established direct pending-handler test seam;
            # unowned callers can never seize a running or cancelled task.
            return False
        return True

    def supersede_correction_jobs(
        self,
        *,
        meeting_id: str,
        segment_ids: list[str],
        except_job_id: str,
        now_ms: int,
    ) -> int:
        meeting_id = _required(meeting_id, "meeting_id")
        except_job_id = _required(except_job_id, "except_job_id")
        normalized_segment_ids = sorted(
            {_required(segment_id, "segment_id") for segment_id in segment_ids if str(segment_id or "").strip()}
        )
        if not normalized_segment_ids:
            return 0
        placeholders = ",".join("?" for _ in normalized_segment_ids)
        completed_at_ms = max(0, int(now_ms))
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = 'evidence_superseded', "
                "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
                "WHERE meeting_id = ? AND kind = 'correction' AND id != ? "
                f"AND evidence_segment_id IN ({placeholders}) "
                "AND status IN ('pending', 'running', 'retry_wait', 'succeeded', 'failed')",
                (
                    completed_at_ms,
                    completed_at_ms,
                    meeting_id,
                    except_job_id,
                    *normalized_segment_ids,
                ),
            )
        return int(result.rowcount)

    def mark_correction_segments_no_change(
        self,
        *,
        meeting_id: str,
        segment_ids: list[str],
        max_input_transcript_seq: int,
        now_ms: int,
        expected_evidence_hashes: Mapping[str, str] | None = None,
    ) -> list[str]:
        """Commit unchanged correction results without overwriting newer revisions."""

        meeting_id = _required(meeting_id, "meeting_id")
        normalized_segment_ids = sorted(
            {
                _required(segment_id, "segment_id")
                for segment_id in segment_ids
                if str(segment_id or "").strip()
            }
        )
        if not normalized_segment_ids:
            return []
        placeholders = ",".join("?" for _ in normalized_segment_ids)
        updated_at_ms = max(0, int(now_ms))
        max_transcript_seq = max(0, int(max_input_transcript_seq))
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT segment_id, evidence_hash FROM transcript_segments WHERE meeting_id = ? "
                f"AND segment_id IN ({placeholders}) AND transcript_seq <= ? "
                "AND revision = 1 AND correction_status IN ('pending', 'processing', 'no_change')",
                (meeting_id, *normalized_segment_ids, max_transcript_seq),
            ).fetchall()
            expected_hashes = dict(expected_evidence_hashes or {})
            committed_segment_ids = sorted(
                str(row["segment_id"]) for row in rows
                if str(row["segment_id"]) not in expected_hashes
                or str(row["evidence_hash"]) == expected_hashes[str(row["segment_id"])]
            )
            if not committed_segment_ids:
                return []
            committed_placeholders = ",".join("?" for _ in committed_segment_ids)
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'no_change', "
                "correction_before_text = normalized_text, correction_after_text = normalized_text, "
                "correction_error_class = NULL, correction_updated_at_ms = ? "
                "WHERE meeting_id = ? "
                f"AND segment_id IN ({committed_placeholders})",
                (updated_at_ms, meeting_id, *committed_segment_ids),
            )
        return committed_segment_ids

    def get_job(self, job_id: str) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"job not found: {job_id}")
        return self._job_dict(row)
