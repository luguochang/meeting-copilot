from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .errors import TranscriptRevisionIdentityConflict
from .projection_utils import transcript_evidence_hash, transcript_revision_requires_refresh
from .validation import _required


@dataclass(frozen=True, slots=True)
class _TranscriptRevision:
    meeting_id: str
    segment_id: str
    revision_id: str
    expected_evidence_hash: str
    corrected_text: str
    now_ms: int
    idempotency_key: str
    correlation_id: str | None
    causation_id: str | None
    evidence_remap_reason: str | None


class TranscriptRevisionMixin:
    def commit_transcript_revision(
        self,
        *,
        meeting_id: str,
        segment_id: str,
        expected_evidence_hash: str,
        corrected_text: str,
        revision_id: str,
        now_ms: int,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        evidence_remap_reason: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically replace canonical text and append its revision outbox event."""

        meeting_id = _required(meeting_id, "meeting_id")
        segment_id = _required(segment_id, "segment_id")
        expected_evidence_hash = _required(
            expected_evidence_hash,
            "expected_evidence_hash",
        )
        corrected_text = _required(corrected_text, "corrected_text")
        revision_id = _required(revision_id, "revision_id")
        if evidence_remap_reason is not None:
            evidence_remap_reason = _required(
                evidence_remap_reason,
                "evidence_remap_reason",
            )
        now_ms = max(0, int(now_ms))
        idempotency_key = f"transcript.revision:{revision_id}"
        revision = _TranscriptRevision(
            meeting_id=meeting_id, segment_id=segment_id, revision_id=revision_id,
            expected_evidence_hash=expected_evidence_hash, corrected_text=corrected_text, now_ms=now_ms,
            idempotency_key=idempotency_key, correlation_id=correlation_id, causation_id=causation_id,
            evidence_remap_reason=evidence_remap_reason,
        )
        with self._write_transaction():
            updated = self._commit_transcript_revision_locked(revision)
        return updated

    def _existing_transcript_revision_locked(self, existing_event, revision):
        existing_payload = json.loads(existing_event["payload_json"] or "{}")
        if (
            str(existing_event["aggregate_id"]) != revision.segment_id
            or str(existing_payload.get("previous_evidence_hash") or "") != revision.expected_evidence_hash
            or str(existing_payload.get("corrected_text") or "") != revision.corrected_text
        ):
            raise TranscriptRevisionIdentityConflict(
                "transcript revision idempotency key conflicts with its evidence version"
            )
        row = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (revision.meeting_id, revision.segment_id),
        ).fetchone()
        return self._segment_dict(row) if row is not None else None

    def _replace_transcript_segment_locked(self, revision, new_evidence_hash, original_text, row):
        result = self._conn.execute(
            "UPDATE transcript_segments SET normalized_text = ?, evidence_hash = ?, "
            "revision = revision + 1, correction_status = 'changed', "
            "correction_before_text = ?, correction_after_text = ?, "
            "correction_error_class = NULL, correction_updated_at_ms = ?, updated_at_ms = ? "
            "WHERE meeting_id = ? AND segment_id = ? "
            "AND evidence_hash = ? AND revision = ?",
            (
                revision.corrected_text,
                new_evidence_hash,
                original_text,
                revision.corrected_text,
                revision.now_ms,
                revision.now_ms,
                revision.meeting_id,
                revision.segment_id,
                revision.expected_evidence_hash,
                int(row["revision"]),
            ),
        )
        return result

    def _publish_transcript_revision_locked(self, revision, refresh_required, original_text):
        updated_row = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (revision.meeting_id, revision.segment_id),
        ).fetchone()
        updated = self._segment_dict(updated_row)
        self._observe_discussion_revision_locked(revision.meeting_id, revision.segment_id, revision.now_ms)
        if refresh_required:
            self._invalidate_review_sources_locked(
                meeting_id=revision.meeting_id, now_ms=revision.now_ms, source_id=revision.revision_id,
            )
        self._conn.execute(
            "UPDATE asr_checkpoints SET normalized_text = ?, updated_at_ms = ? "
            "WHERE meeting_id = ? AND checkpoint_id = ?",
            (revision.corrected_text, revision.now_ms, revision.meeting_id, revision.segment_id),
        )
        paragraph_rows = self._conn.execute(
            "SELECT paragraph_id FROM semantic_paragraph_checkpoints WHERE meeting_id = ? AND checkpoint_id = ?",
            (revision.meeting_id, revision.segment_id),
        ).fetchall()
        for paragraph_row in paragraph_rows:
            self._rebuild_semantic_paragraph_locked(
                meeting_id=revision.meeting_id,
                paragraph_id=str(paragraph_row["paragraph_id"]),
                now_ms=revision.now_ms,
            )
        self._append_event_locked(
            meeting_id=revision.meeting_id,
            event_type="transcript.segment.revised",
            aggregate_type="transcript_segment",
            aggregate_id=revision.segment_id,
            occurred_at_ms=revision.now_ms,
            idempotency_key=revision.idempotency_key,
            payload={
                **updated,
                "original_text": original_text,
                "corrected_text": revision.corrected_text,
                "revision_id": revision.revision_id,
                "previous_evidence_hash": revision.expected_evidence_hash,
                "refresh_required": refresh_required,
            },
            correlation_id=revision.correlation_id,
            causation_id=revision.causation_id,
        )
        return updated

    def _apply_transcript_revision_locked(self, revision):
        row = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (revision.meeting_id, revision.segment_id),
        ).fetchone()
        if row is None or row["evidence_hash"] != revision.expected_evidence_hash:
            return None
        original_text = str(row["normalized_text"])
        if original_text == revision.corrected_text:
            return self._segment_dict(row)
        new_evidence_hash = transcript_evidence_hash(revision.segment_id, revision.corrected_text)
        refresh_required = transcript_revision_requires_refresh(original_text, revision.corrected_text)
        latest_answer = self._conn.execute(
            "SELECT suggestion_id FROM suggestions WHERE meeting_id = ? AND kind = 'answer' "
            "AND status IN ('draft', 'committed') ORDER BY evidence_transcript_seq DESC, created_at_ms DESC LIMIT 1",
            (revision.meeting_id,),
        ).fetchone()

        result = self._replace_transcript_segment_locked(revision, new_evidence_hash, original_text, row)
        if result.rowcount != 1:
            return None
        updated = self._publish_transcript_revision_locked(revision, refresh_required, original_text)

        suggestion_rows = self._revise_dependent_suggestions_locked(revision, refresh_required, new_evidence_hash, updated)

        self._replace_affected_answers_locked(suggestion_rows, revision, refresh_required, latest_answer)

        self._replace_unbound_answer_jobs_locked(revision)

        self._replace_revised_suggestion_jobs_locked(revision, suggestion_rows, updated, new_evidence_hash, refresh_required)
        self._update_meeting_state_locked(
            meeting_id=revision.meeting_id,
            segments=[updated],
            now_ms=revision.now_ms,
            causation_id=revision.revision_id,
        )
        return updated

    def _commit_transcript_revision_locked(self, revision):
        existing_event = self._conn.execute(
            "SELECT aggregate_id, payload_json FROM meeting_events "
            "WHERE meeting_id = ? AND idempotency_key = ?",
            (revision.meeting_id, revision.idempotency_key),
        ).fetchone()
        if existing_event is not None:
            return self._existing_transcript_revision_locked(existing_event, revision)

        updated = self._apply_transcript_revision_locked(revision)
        return updated

    def _settle_ended_correction_orphans_locked(self, meeting_id: str, now_ms: int) -> None:
        """Settle unchecked segments conservatively after all work is terminal."""
        eligible = self._conn.execute(
            "SELECT 1 FROM meetings WHERE id = ? AND state = 'ended' "
            "AND NOT EXISTS (SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
            "AND status IN ('pending', 'retry_wait', 'running'))",
            (meeting_id, meeting_id),
        ).fetchone()
        if eligible is not None:
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'failed_preserved_original', "
                "correction_error_class = 'correction_not_evaluated', correction_updated_at_ms = ? "
                "WHERE meeting_id = ? AND correction_status IN ('pending', 'processing')",
                (now_ms, meeting_id),
            )
