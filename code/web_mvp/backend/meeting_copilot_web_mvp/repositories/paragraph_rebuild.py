from __future__ import annotations

import time
from typing import Any

from .constants import SEMANTIC_PARAGRAPH_PROJECTION_VERSION
from .projection_utils import _merge_semantic_checkpoint_text


class ParagraphRebuildMixin:
    def _rebuild_semantic_paragraph_locked(
        self,
        *,
        meeting_id: str,
        paragraph_id: str,
        now_ms: int,
    ) -> dict[str, Any]:
        paragraph = self._conn.execute(
            "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? AND paragraph_id = ?",
            (meeting_id, paragraph_id),
        ).fetchone()
        if paragraph is None:
            raise KeyError(f"semantic paragraph not found: {meeting_id}/{paragraph_id}")
        checkpoints = self._conn.execute(
            "SELECT c.*, segment.speaker_id AS speaker_id, "
            "segment.speaker_label AS speaker_label, "
            "segment.speaker_confidence AS speaker_confidence FROM asr_checkpoints c "
            "JOIN semantic_paragraph_checkpoints pc ON pc.meeting_id = c.meeting_id "
            "AND pc.checkpoint_id = c.checkpoint_id "
            "JOIN transcript_segments segment ON segment.meeting_id = c.meeting_id "
            "AND segment.segment_id = c.checkpoint_id "
            "WHERE pc.meeting_id = ? AND pc.paragraph_id = ? "
            "ORDER BY pc.ordinal",
            (meeting_id, paragraph_id),
        ).fetchall()
        if not checkpoints:
            raise RuntimeError(f"semantic paragraph has no checkpoints: {paragraph_id}")
        text, end_ms, speaker_id, speaker_label, speaker_confidence = self._summarize_paragraph_checkpoints(
            checkpoints,
        )
        self._write_paragraph_projection_locked(
            paragraph, text, end_ms, speaker_id, speaker_label, speaker_confidence, now_ms, meeting_id,
            paragraph_id,
        )
        row = self._conn.execute(
            "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? AND paragraph_id = ?",
            (meeting_id, paragraph_id),
        ).fetchone()
        return self._semantic_paragraph_dict(row, checkpoint_ids=[str(item["checkpoint_id"]) for item in checkpoints])

    def _summarize_paragraph_checkpoints(self, checkpoints):
        text = ""
        for checkpoint in checkpoints:
            text = _merge_semantic_checkpoint_text(text, checkpoint["normalized_text"] or checkpoint["text"])
        end_ms = max(int(checkpoint["ended_at_ms"] or checkpoint["started_at_ms"] or 0) for checkpoint in checkpoints)
        first_speaker_id = checkpoints[0]["speaker_id"]
        has_one_speaker = all(checkpoint["speaker_id"] == first_speaker_id for checkpoint in checkpoints)
        speaker_id = first_speaker_id if has_one_speaker else None
        speaker_label = checkpoints[0]["speaker_label"] if speaker_id is not None else None
        confidence_values = [checkpoint["speaker_confidence"] for checkpoint in checkpoints]
        speaker_confidence = (
            min(float(value) for value in confidence_values)
            if speaker_id is not None and all(value is not None for value in confidence_values)
            else None
        )
        return text, end_ms, speaker_id, speaker_label, speaker_confidence

    def _write_paragraph_projection_locked(
        self, paragraph, text, end_ms, speaker_id, speaker_label, speaker_confidence, now_ms, meeting_id,
        paragraph_id,
    ):
        changed = (
            paragraph["text"] != text
            or paragraph["end_ms"] != end_ms
            or paragraph["speaker_id"] != speaker_id
            or paragraph["speaker_label"] != speaker_label
            or paragraph["speaker_confidence"] != speaker_confidence
        )
        self._conn.execute(
            "UPDATE semantic_paragraphs SET text = ?, end_ms = ?, speaker_id = ?, "
            "speaker_label = ?, speaker_confidence = ?, revision = revision + ?, "
            "updated_at_ms = ? WHERE meeting_id = ? AND paragraph_id = ?",
            (
                text,
                end_ms,
                speaker_id,
                speaker_label,
                speaker_confidence,
                int(changed),
                now_ms,
                meeting_id,
                paragraph_id,
            ),
        )

    def _migrate_semantic_paragraph_projection(self) -> None:
        """Rebuild derived reading blocks when deterministic grouping rules change."""

        with self._write_transaction():
            meeting_rows = self._conn.execute(
                "SELECT DISTINCT meeting_id FROM semantic_paragraphs "
                "WHERE projection_version < ? ORDER BY meeting_id",
                (SEMANTIC_PARAGRAPH_PROJECTION_VERSION,),
            ).fetchall()
            for meeting_row in meeting_rows:
                meeting_id = str(meeting_row["meeting_id"])
                checkpoints = self._conn.execute(
                    "SELECT checkpoint.*, segment.segment_id AS segment_id, "
                    "segment.source_track AS source_track, segment.speaker_id AS speaker_id, "
                    "segment.speaker_label AS speaker_label, "
                    "segment.speaker_confidence AS speaker_confidence "
                    "FROM asr_checkpoints checkpoint "
                    "JOIN transcript_segments segment ON segment.meeting_id = checkpoint.meeting_id "
                    "AND segment.segment_id = checkpoint.checkpoint_id "
                    "WHERE checkpoint.meeting_id = ? AND segment.duplicate_of_segment_id IS NULL "
                    "ORDER BY checkpoint.transcript_seq",
                    (meeting_id,),
                ).fetchall()
                if not checkpoints:
                    continue
                self._conn.execute(
                    "DELETE FROM semantic_paragraph_checkpoints WHERE meeting_id = ?",
                    (meeting_id,),
                )
                self._conn.execute(
                    "DELETE FROM semantic_paragraphs WHERE meeting_id = ?",
                    (meeting_id,),
                )
                for checkpoint in checkpoints:
                    self._project_semantic_paragraph_locked(
                        meeting_id=meeting_id,
                        checkpoint=dict(checkpoint),
                        now_ms=int(checkpoint["updated_at_ms"] or checkpoint["created_at_ms"] or 0),
                    )
                meeting = self._conn.execute(
                    "SELECT state, updated_at_ms FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                if meeting is not None and str(meeting["state"]) != "live":
                    self._conn.execute(
                        "UPDATE semantic_paragraphs SET status = 'stable', updated_at_ms = MAX(updated_at_ms, ?) "
                        "WHERE meeting_id = ? AND status = 'active'",
                        (int(meeting["updated_at_ms"] or 0), meeting_id),
                    )

    def _migrate_source_less_replay_duplicates(self) -> None:
        """Repair legacy finals replayed without their original source track."""

        now_ms = int(time.time() * 1_000)
        with self._write_transaction():
            replay_rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE source_track IS NULL "
                "AND duplicate_of_segment_id IS NULL AND started_at_ms IS NOT NULL "
                "AND ended_at_ms IS NOT NULL ORDER BY meeting_id, transcript_seq"
            ).fetchall()
            for replay in replay_rows:
                duplicate_match = self._find_source_duplicate_locked(
                    meeting_id=str(replay["meeting_id"]),
                    source_track=None,
                    normalized_text=str(replay["normalized_text"]),
                    started_at_ms=int(replay["started_at_ms"]),
                    ended_at_ms=int(replay["ended_at_ms"]),
                    before_transcript_seq=int(replay["transcript_seq"]),
                )
                if duplicate_match is None:
                    continue

                meeting_id = str(replay["meeting_id"])
                segment_id = str(replay["segment_id"])
                duplicate_of_segment_id = str(duplicate_match[0]["segment_id"])
                similarity = float(duplicate_match[1])
                paragraph_rows = self._conn.execute(
                    "SELECT paragraph_id FROM semantic_paragraph_checkpoints "
                    "WHERE meeting_id = ? AND checkpoint_id = ?",
                    (meeting_id, segment_id),
                ).fetchall()

                self._repair_duplicate_replay_rows_locked(
                    duplicate_of_segment_id, similarity, now_ms, meeting_id, segment_id,
                )
                self._repair_replay_paragraphs_locked(paragraph_rows, meeting_id, now_ms)

    def _repair_duplicate_replay_rows_locked(
        self, duplicate_of_segment_id, similarity, now_ms, meeting_id, segment_id,
    ):
        self._conn.execute(
            "UPDATE transcript_segments SET duplicate_of_segment_id = ?, "
            "source_duplicate_similarity = ?, correction_status = 'no_change', "
            "correction_error_class = NULL, updated_at_ms = MAX(updated_at_ms, ?) "
            "WHERE meeting_id = ? AND segment_id = ?",
            (duplicate_of_segment_id, similarity, now_ms, meeting_id, segment_id),
        )
        self._conn.execute(
            "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, lease_until_ms = NULL, "
            "error_class = 'evidence_superseded', completed_at_ms = COALESCE(completed_at_ms, ?), "
            "updated_at_ms = MAX(updated_at_ms, ?) WHERE meeting_id = ? "
            "AND evidence_segment_id = ? "
            "AND status IN ('pending', 'running', 'retry_wait', 'succeeded', 'failed')",
            (now_ms, now_ms, meeting_id, segment_id),
        )
        self._conn.execute(
            "UPDATE suggestions SET status = 'superseded', updated_at_ms = MAX(updated_at_ms, ?) "
            "WHERE meeting_id = ? AND evidence_segment_id = ? "
            "AND status IN ('draft', 'committed')",
            (now_ms, meeting_id, segment_id),
        )
        self._conn.execute(
            "DELETE FROM semantic_paragraph_checkpoints "
            "WHERE meeting_id = ? AND checkpoint_id = ?",
            (meeting_id, segment_id),
        )

    def _repair_replay_paragraphs_locked(self, paragraph_rows, meeting_id, now_ms):
        for paragraph_row in paragraph_rows:
            paragraph_id = str(paragraph_row["paragraph_id"])
            checkpoint_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM semantic_paragraph_checkpoints "
                    "WHERE meeting_id = ? AND paragraph_id = ?",
                    (meeting_id, paragraph_id),
                ).fetchone()[0]
            )
            if checkpoint_count == 0:
                self._conn.execute(
                    "DELETE FROM semantic_paragraphs "
                    "WHERE meeting_id = ? AND paragraph_id = ?",
                    (meeting_id, paragraph_id),
                )
            else:
                self._rebuild_semantic_paragraph_locked(
                    meeting_id=meeting_id,
                    paragraph_id=paragraph_id,
                    now_ms=now_ms,
                )
