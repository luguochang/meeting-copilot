from __future__ import annotations

import sqlite3
from typing import Any, Sequence

from .validation import _public_job_error_class, _required


class AnswerJobStateMixin:
    def _reject_failed_suggestion_drafts_locked(
        self,
        *,
        job_row: sqlite3.Row | None,
        now_ms: int,
    ) -> None:
        if (
            job_row is None
            or job_row["kind"] not in {"suggestion", "answer"}
            or job_row["status"] != "failed"
        ):
            return
        draft_rows = self._conn.execute(
            "SELECT * FROM suggestions WHERE job_id = ? AND status = 'draft' ORDER BY created_at_ms, suggestion_id",
            (job_row["id"],),
        ).fetchall()
        for draft_row in draft_rows:
            suggestion_id = str(draft_row["suggestion_id"])
            error_class = _public_job_error_class(job_row["error_class"])
            updated = self._conn.execute(
                "UPDATE suggestions SET status = 'rejected', error_class = ?, updated_at_ms = ? "
                "WHERE suggestion_id = ? AND job_id = ? AND status = 'draft'",
                (error_class, now_ms, suggestion_id, job_row["id"]),
            )
            if updated.rowcount != 1:
                continue
            rejected_row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
            rejected = self._suggestion_dict(rejected_row)
            self._append_event_locked(
                meeting_id=str(rejected_row["meeting_id"]),
                event_type="suggestion.rejected",
                aggregate_type="suggestion",
                aggregate_id=suggestion_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"suggestion.rejected:{suggestion_id}:{job_row['id']}",
                payload={
                    **rejected,
                    "error_class": error_class,
                },
                correlation_id=str(rejected_row["generation_id"]),
                causation_id=str(job_row["id"]),
            )

    def _supersede_answer_drafts_locked(
        self,
        *,
        job_ids: Sequence[str],
        replacement_job_id: str | None,
        now_ms: int,
    ) -> None:
        for job_id in job_ids:
            draft_rows = self._conn.execute(
                "SELECT * FROM suggestions WHERE job_id = ? AND kind = 'answer' "
                "AND status = 'draft' ORDER BY created_at_ms, suggestion_id",
                (job_id,),
            ).fetchall()
            for draft_row in draft_rows:
                suggestion_id = str(draft_row["suggestion_id"])
                changed = self._conn.execute(
                    "UPDATE suggestions SET status = 'superseded', updated_at_ms = ? "
                    "WHERE suggestion_id = ? AND status = 'draft'",
                    (now_ms, suggestion_id),
                )
                if changed.rowcount != 1:
                    continue
                updated_row = self._conn.execute(
                    "SELECT * FROM suggestions WHERE suggestion_id = ?",
                    (suggestion_id,),
                ).fetchone()
                updated = self._suggestion_dict(updated_row)
                self._append_event_locked(
                    meeting_id=str(updated_row["meeting_id"]),
                    event_type="suggestion.superseded",
                    aggregate_type="suggestion",
                    aggregate_id=suggestion_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=(
                        f"suggestion.superseded:{suggestion_id}:"
                        f"{replacement_job_id or 'newer_answer'}"
                    ),
                    payload={
                        **updated,
                        "replacement_job_id": replacement_job_id,
                    },
                    correlation_id=str(updated_row["generation_id"]),
                    causation_id=replacement_job_id or job_id,
                )

    def supersede_queued_answer_jobs(
        self,
        *,
        meeting_id: str,
        replacement_job_id: str,
        now_ms: int,
    ) -> int:
        """Cancel older queued answers once a newer remote question is confirmed."""

        meeting_id = _required(meeting_id, "meeting_id")
        replacement_job_id = _required(replacement_job_id, "replacement_job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT id FROM jobs WHERE meeting_id = ? AND kind = 'answer' "
                "AND id != ? AND status IN ('pending', 'retry_wait') "
                "ORDER BY created_at_ms, id",
                (meeting_id, replacement_job_id),
            ).fetchall()
            job_ids = tuple(str(row["id"]) for row in rows)
            if not job_ids:
                return 0
            placeholders = ",".join("?" for _ in job_ids)
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', error_class = 'evidence_superseded', "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id IN ("
                + placeholders
                + ") AND status IN ('pending', 'retry_wait')",
                (now_ms, now_ms, *job_ids),
            )
            self._supersede_answer_drafts_locked(
                job_ids=job_ids,
                replacement_job_id=replacement_job_id,
                now_ms=now_ms,
            )
        return len(job_ids)

    def get_coach_input_context(self, meeting_id: str, scene: str = "general") -> dict[str, Any]:
        from ..user_memory import capture_input_context, memory_context

        with self._write_transaction():
            return {"input_context": capture_input_context(self._conn, meeting_id, scene),
                    "user_memory": memory_context(self._conn, meeting_id, scene)}
