from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from .projection_utils import _stable_id


class RevisionDependenciesMixin:
    def _remap_suggestion_revision_locked(
        self, suggestion_row, revision, new_evidence_hash, updated, suggestion_id,
    ):
        bindings = json.loads(suggestion_row["context_evidence_json"] or "[]")
        for binding in bindings:
            if binding.get("segment_id") == revision.segment_id:
                binding.update(evidence_hash=new_evidence_hash, revision=int(updated["revision"]))
        is_anchor = suggestion_row["evidence_segment_id"] == revision.segment_id
        self._conn.execute(
            "UPDATE suggestions SET evidence_hash = ?, state_revision = ?, context_evidence_json = ?, "
            "updated_at_ms = ? WHERE suggestion_id = ?",
            (
                new_evidence_hash if is_anchor else suggestion_row["evidence_hash"],
                int(updated["revision"]) if is_anchor else int(suggestion_row["state_revision"]),
                json.dumps(bindings, ensure_ascii=False), revision.now_ms, suggestion_id,
            ),
        )
        if suggestion_row["kind"] == "answer":
            # Unstarted Deep work may reuse meaning-preserved
            # text, but must carry the current anchor/paragraph
            # versions when it eventually builds its request.
            self._conn.execute(
                "UPDATE jobs SET evidence_hash = (SELECT evidence_hash FROM transcript_segments "
                "WHERE meeting_id = jobs.meeting_id AND segment_id = jobs.evidence_segment_id), "
                "input_version = COALESCE((SELECT p.revision FROM semantic_paragraph_checkpoints c "
                "JOIN semantic_paragraphs p ON p.meeting_id = c.meeting_id AND p.paragraph_id = c.paragraph_id "
                "WHERE c.meeting_id = jobs.meeting_id AND c.checkpoint_id = jobs.evidence_segment_id), input_version), "
                "updated_at_ms = ? WHERE meeting_id = ? AND kind = 'intelligence' AND work_item_id = ? "
                "AND status IN ('pending', 'retry_wait')",
                (revision.now_ms, revision.meeting_id, suggestion_id),
            )

    def _revise_dependent_suggestions_locked(
        self, revision, refresh_required, new_evidence_hash, updated,
    ):
        suggestion_rows = self._conn.execute(
            "SELECT * FROM suggestions WHERE meeting_id = ? "
            "AND ((evidence_segment_id = ? AND evidence_hash = ?) OR EXISTS ("
            "SELECT 1 FROM json_each(suggestions.context_evidence_json) AS binding "
            "WHERE json_extract(binding.value, '$.segment_id') = ? "
            "AND json_extract(binding.value, '$.evidence_hash') = ?)) "
            "AND status IN ('draft', 'committed')",
            (revision.meeting_id, revision.segment_id, revision.expected_evidence_hash, revision.segment_id, revision.expected_evidence_hash),
        ).fetchall()
        for suggestion_row in suggestion_rows:
            suggestion_id = str(suggestion_row["suggestion_id"])
            can_remap = not refresh_required and revision.evidence_remap_reason is not None and suggestion_row["status"] == "committed"
            if can_remap:
                self._remap_suggestion_revision_locked(suggestion_row, revision, new_evidence_hash, updated, suggestion_id)
                relation_event = "suggestion.evidence.remapped"
            else:
                self._conn.execute(
                    "UPDATE suggestions SET status = 'superseded', error_class = 'transcript_revised', updated_at_ms = ? WHERE suggestion_id = ?",
                    (revision.now_ms, suggestion_id),
                )
                relation_event = "suggestion.superseded"
            relation_row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
            self._append_event_locked(
                meeting_id=revision.meeting_id,
                event_type=relation_event,
                aggregate_type="suggestion",
                aggregate_id=suggestion_id,
                occurred_at_ms=revision.now_ms,
                idempotency_key=f"{relation_event}:{suggestion_id}:{revision.revision_id}",
                payload={
                    **self._suggestion_dict(relation_row),
                    "previous_evidence_hash": revision.expected_evidence_hash,
                    "evidence_remap_reason": revision.evidence_remap_reason,
                    "revised_segment_id": revision.segment_id,
                    "refresh_required": refresh_required,
                },
                correlation_id=revision.correlation_id,
                causation_id=revision.revision_id,
            )
        return suggestion_rows

    def _replace_affected_answers_locked(
        self, suggestion_rows, revision, refresh_required, latest_answer,
    ):
        # Cancel old fast/deep generations immediately, including those
        # whose question anchor is unchanged but whose earlier context is
        # revised. A late Provider response cannot cross the lease barrier.
        affected_answers = [item for item in suggestion_rows if item["kind"] == "answer"]
        invalidated_answers = [
            item for item in affected_answers
            if refresh_required or revision.evidence_remap_reason is None or item["status"] == "draft"
        ]
        for answer in invalidated_answers:
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = 'evidence_superseded', completed_at_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND status IN ('pending', 'retry_wait', 'running') "
                "AND (id = ? OR (kind = 'intelligence' AND work_item_id = ?))",
                (revision.now_ms, revision.now_ms, revision.meeting_id, answer["job_id"], answer["suggestion_id"]),
            )
        newest_affected = next((
            item for item in invalidated_answers
            if latest_answer is not None and item["suggestion_id"] == latest_answer["suggestion_id"]
        ), None)
        if newest_affected is not None:
            self._enqueue_revised_answer_locked(
                answer=newest_affected, revision_id=revision.revision_id, now_ms=revision.now_ms,
            )

    def _replace_unbound_answer_jobs_locked(self, revision):
        # A correction can arrive after enqueue/claim but before the
        # first draft exists. Replace those old-anchor jobs too, otherwise
        # their initial evidence check fails permanently with no answer.
        unbound_answer_jobs = self._conn.execute(
            "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'answer' "
            "AND evidence_segment_id = ? AND evidence_hash = ? "
            "AND status IN ('pending', 'retry_wait', 'running') "
            "AND NOT EXISTS (SELECT 1 FROM suggestions WHERE suggestions.job_id = jobs.id)",
            (revision.meeting_id, revision.segment_id, revision.expected_evidence_hash),
        ).fetchall()
        for answer_job in unbound_answer_jobs:
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = 'evidence_superseded', completed_at_ms = ?, updated_at_ms = ? WHERE id = ?",
                (revision.now_ms, revision.now_ms, answer_job["id"]),
            )
        if unbound_answer_jobs:
            newest_unbound = max(unbound_answer_jobs, key=lambda item: (int(item["input_transcript_seq"]), int(item["created_at_ms"])))
            self._enqueue_revised_answer_locked(
                answer={
                    "meeting_id": revision.meeting_id,
                    "evidence_segment_id": revision.segment_id,
                    "suggestion_id": newest_unbound["work_item_id"],
                    "job_id": newest_unbound["id"],
                },
                revision_id=revision.revision_id, now_ms=revision.now_ms,
            )

    def _replace_revised_suggestion_jobs_locked(
        self, revision, suggestion_rows, updated, new_evidence_hash, refresh_required,
    ):
        active_suggestion_jobs = self._conn.execute(
            "SELECT id FROM jobs WHERE meeting_id = ? AND kind = 'suggestion' "
            "AND evidence_segment_id = ? AND evidence_hash = ? "
            "AND status IN ('pending', 'retry_wait', 'running')",
            (revision.meeting_id, revision.segment_id, revision.expected_evidence_hash),
        ).fetchall()
        if active_suggestion_jobs:
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = 'evidence_superseded', "
                "completed_at_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND kind = 'suggestion' "
                "AND evidence_segment_id = ? AND evidence_hash = ? "
                "AND status IN ('pending', 'retry_wait', 'running')",
                (
                    revision.now_ms,
                    revision.now_ms,
                    revision.meeting_id,
                    revision.segment_id,
                    revision.expected_evidence_hash,
                ),
            )
            has_remapped_commit = any(
                not refresh_required and revision.evidence_remap_reason is not None and row["status"] == "committed" for row in suggestion_rows
            )
            if not has_remapped_commit:
                replacement_job_id = _stable_id("job", revision.meeting_id, revision.revision_id, "suggestion")
                self._conn.execute(
                    "INSERT OR IGNORE INTO jobs ("
                    "id, meeting_id, kind, status, priority, input_transcript_seq, "
                    "input_version, evidence_segment_id, evidence_hash, generation_id, "
                    "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
                    "created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, 'suggestion', 'pending', 90, ?, ?, ?, ?, ?, ?, 0, 3, ?, ?, ?)",
                    (
                        replacement_job_id,
                        revision.meeting_id,
                        int(updated["transcript_seq"]),
                        int(updated["revision"]),
                        revision.segment_id,
                        new_evidence_hash,
                        f"suggestion:{revision.meeting_id}:{revision.revision_id}",
                        f"suggestion:{revision.meeting_id}:revision:{revision.revision_id}",
                        revision.now_ms,
                        revision.now_ms,
                        revision.now_ms,
                    ),
                )

    def _enqueue_revised_answer_locked(self, *, answer: Mapping[str, Any] | sqlite3.Row, revision_id: str, now_ms: int) -> None:
        meeting_id = str(answer["meeting_id"])
        meeting = self._conn.execute("SELECT state FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if meeting is None or meeting["state"] != "live":
            return
        anchor = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (meeting_id, answer["evidence_segment_id"]),
        ).fetchone()
        if anchor is None:
            return
        newer_job = self._conn.execute(
            "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'answer' "
            "AND input_transcript_seq > ? AND status IN ('pending', 'retry_wait', 'running') LIMIT 1",
            (meeting_id, anchor["transcript_seq"]),
        ).fetchone()
        if newer_job is not None:
            return
        old_job = self._conn.execute("SELECT trigger_type FROM jobs WHERE id = ?", (answer["job_id"],)).fetchone()
        is_discussion = old_job is not None and old_job["trigger_type"] in {"discussion", "transcript_revision_discussion"}
        trigger_type = "transcript_revision_discussion" if is_discussion else "transcript_revision"
        previous_answer_id = str(answer["suggestion_id"] or "").strip() or None
        source_identity = previous_answer_id or str(answer["job_id"])
        job_id = _stable_id("job", meeting_id, source_identity, revision_id, "answer")
        self._conn.execute(
            "INSERT OR IGNORE INTO jobs (id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
            "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, idempotency_key, "
            "attempts, max_attempts, next_attempt_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, 'answer', 'pending', 140, ?, ?, ?, ?, ?, ?, ?, ?, 0, 3, ?, ?, ?, ?)",
            (
                job_id, meeting_id, int(anchor["transcript_seq"]), int(anchor["revision"]),
                str(anchor["segment_id"]), str(anchor["evidence_hash"]), f"answer-revision:{job_id}", trigger_type,
                previous_answer_id, f"answer:revision:{source_identity}:{revision_id}",
                now_ms, now_ms, now_ms, now_ms,
            ),
        )
