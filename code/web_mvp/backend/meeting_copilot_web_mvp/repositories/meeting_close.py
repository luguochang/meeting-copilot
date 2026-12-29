from __future__ import annotations

import json
import sqlite3
from typing import Any

from .constants import REVIEW_JOB_DEADLINE_MS, REVIEW_JOB_KINDS
from .projection_utils import _stable_id
from .validation import _required


class MeetingCloseMixin:
    def end_meeting(
        self,
        *,
        meeting_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            # A realtime intelligence request is useful only while the live
            # meeting is open. Cancel work that has not entered the provider
            # yet in this transaction so correction can proceed immediately
            # after end. A running request is deliberately left alone: the
            # handler owns its provider reservation and releases it in its
            # ``finally`` block when the synchronous request returns.
            self._cancel_pending_intelligence_locked(
                meeting_id=meeting_id,
                now_ms=now_ms,
            )
            # In-flight copilot deltas and queued manual requests must stop at the same boundary.
            getattr(self, "_copilot_claims", {}).pop(meeting_id, None)
            if row["state"] != "ended":
                self._conn.execute(
                    "UPDATE meetings SET state = 'ended', ended_at_ms = ?, "
                    "revision = revision + 1, updated_at_ms = ? WHERE id = ?",
                    (now_ms, now_ms, meeting_id),
                )
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="meeting.ended",
                    aggregate_type="meeting",
                    aggregate_id=meeting_id,
                    occurred_at_ms=now_ms,
                    idempotency_key="meeting.ended",
                    payload={"meeting_id": meeting_id, "state": "ended", "ended_at_ms": now_ms},
                    correlation_id=correlation_id,
                )
                self._settle_active_paragraphs_locked(meeting_id, now_ms)
                latest_segment = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                    "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
                    (meeting_id,),
                ).fetchone()
                if latest_segment is not None:
                    self._enqueue_closing_jobs_locked(meeting_id, now_ms, latest_segment)
            ended = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
        return self._meeting_dict(ended)

    def _settle_active_paragraphs_locked(self, meeting_id: str, now_ms: int) -> None:
        active_paragraphs = self._conn.execute(
            "SELECT paragraph_id FROM semantic_paragraphs WHERE meeting_id = ? AND status = 'active'",
            (meeting_id,),
        ).fetchall()
        if active_paragraphs:
            self._conn.execute(
                "UPDATE semantic_paragraphs SET status = 'stable', updated_at_ms = ? "
                "WHERE meeting_id = ? AND status = 'active'",
                (now_ms, meeting_id),
            )

    def _enqueue_closing_jobs_locked(self, meeting_id: str, now_ms: int, latest_segment: sqlite3.Row) -> None:
        review_source = self._canonical_transcript_state_locked(meeting_id)
        existing_correction = self._conn.execute(
            "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
            "AND input_transcript_seq = ? AND input_version = ? "
            "AND evidence_segment_id = ? AND evidence_hash = ? "
            "AND status IN ('pending', 'running', 'retry_wait', 'succeeded') LIMIT 1",
            (
                meeting_id,
                int(latest_segment["transcript_seq"]),
                int(latest_segment["revision"]),
                str(latest_segment["segment_id"]),
                str(latest_segment["evidence_hash"]),
            ),
        ).fetchone()
        end_job_specs = [
            ("minutes", 60),
            ("approach", 50),
            ("index", 40),
        ]
        end_job_specs.insert(0, ("correction", 120))
        for kind, priority in end_job_specs:
            if kind == "correction" and existing_correction is not None:
                continue
            job_id = _stable_id("job", meeting_id, "meeting.ended", kind)
            deadline_at_ms = (
                now_ms + REVIEW_JOB_DEADLINE_MS
                if kind in REVIEW_JOB_KINDS
                else None
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO jobs ("
                "id, meeting_id, kind, status, priority, input_transcript_seq, "
                "input_version, evidence_segment_id, evidence_hash, generation_id, "
                "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
                "deadline_at_ms, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, NULL, ?, 0, 3, ?, ?, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    kind,
                    priority,
                    int(latest_segment["transcript_seq"]),
                    review_source["revision"] if kind in REVIEW_JOB_KINDS else int(latest_segment["revision"]),
                    str(latest_segment["segment_id"]),
                    review_source["hash"] if kind in REVIEW_JOB_KINDS else str(latest_segment["evidence_hash"]),
                    f"{kind}:{meeting_id}:meeting.ended",
                    now_ms,
                    deadline_at_ms,
                    now_ms,
                    now_ms,
                ),
            )

    def _cancel_pending_intelligence_locked(
        self,
        *,
        meeting_id: str,
        now_ms: int,
    ) -> list[str]:
        """Cancel unclaimed realtime intelligence for a meeting.

        This helper must run under ``_write_transaction``. Running jobs are
        intentionally excluded because their in-process Provider request
        cannot be forcefully interrupted without risking overlapping work
        once the correction lane is released.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        rows = self._conn.execute(
            "SELECT id FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
            "AND status IN ('pending', 'retry_wait') ORDER BY created_at_ms, id",
            (meeting_id,),
        ).fetchall()
        if not rows:
            return []
        job_ids = [str(row["id"]) for row in rows]
        self._conn.execute(
            "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
            "lease_until_ms = NULL, error_class = 'meeting_ended', "
            "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
            "WHERE meeting_id = ? AND kind = 'intelligence' "
            "AND status IN ('pending', 'retry_wait')",
            (now_ms, now_ms, meeting_id),
        )
        return job_ids

    def save_suggestion_feedback(
        self,
        *,
        meeting_id: str,
        suggestion_id: str,
        feedback: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        suggestion_id = _required(suggestion_id, "suggestion_id")
        feedback = _required(feedback, "feedback")
        if feedback not in {"kept", "ignored", "false_positive", "too_late"}:
            raise ValueError(f"unsupported suggestion feedback: {feedback}")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ?",
                (meeting_id, suggestion_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"suggestion not found: {suggestion_id}")
            if row["feedback"] != feedback:
                self._conn.execute(
                    "UPDATE suggestions SET feedback = ?, feedback_at_ms = ?, updated_at_ms = ? "
                    "WHERE meeting_id = ? AND suggestion_id = ?",
                    (feedback, now_ms, now_ms, meeting_id, suggestion_id),
                )
                updated_row = self._conn.execute(
                    "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ?",
                    (meeting_id, suggestion_id),
                ).fetchone()
                updated = self._suggestion_dict(updated_row)
                feedback_seq = int(self._conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM meeting_events WHERE meeting_id=?", (meeting_id,)).fetchone()[0])
                feedback_context = {
                    "question": row["question_text"] if "question_text" in row.keys() else None,
                    "generation_id": row["generation_id"],
                    "evidence_hash": row["evidence_hash"],
                    "input_context": json.loads(row["input_context_json"] or "{}"),
                    "source_evidence": json.loads(row["source_evidence_json"] or "[]"),
                }
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="suggestion.feedback.updated",
                    aggregate_type="suggestion",
                    aggregate_id=suggestion_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"suggestion.feedback:{suggestion_id}:{feedback}:{feedback_seq}",
                    payload={**updated, "feedback_context": feedback_context},
                    correlation_id=correlation_id,
                )
            else:
                updated = self._suggestion_dict(row)
        return updated
