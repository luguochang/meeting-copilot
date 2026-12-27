from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from .constants import (
    DUAL_RECORDING_TRACKS,
    SEMANTIC_PARAGRAPH_GAP_MS,
    SEMANTIC_PARAGRAPH_HARD_MAX_CHARACTERS,
    SEMANTIC_PARAGRAPH_HARD_MAX_DURATION_MS,
    SEMANTIC_PARAGRAPH_MIN_DURATION_MS,
    SEMANTIC_PARAGRAPH_MIN_SENTENCES,
    SEMANTIC_PARAGRAPH_PROJECTION_VERSION,
    SEMANTIC_PARAGRAPH_TARGET_MAX_CHARACTERS,
    SEMANTIC_PARAGRAPH_TARGET_MAX_DURATION_MS,
    SEMANTIC_PARAGRAPH_TARGET_MAX_SENTENCES,
    SOURCE_DUPLICATE_MIN_SIMILARITY,
)
from .projection_utils import _semantic_sentence_count, _stable_id
from .validation import (
    _positive_int_or_error,
    _required,
    _source_duplicate_similarity,
    _source_duplicate_text,
    _source_duplicate_timeline_matches,
    _validated_transcript_source_track,
)


class SemanticParagraphMixin:
    def _project_semantic_paragraph_locked(
        self,
        *,
        meeting_id: str,
        checkpoint: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any]:
        checkpoint_id = _required(str(checkpoint.get("segment_id") or ""), "checkpoint.segment_id")
        final_id = _required(str(checkpoint.get("final_id") or ""), "checkpoint.final_id")
        transcript_seq = _positive_int_or_error(checkpoint.get("transcript_seq"), "checkpoint.transcript_seq")
        text = _required(str(checkpoint.get("text") or ""), "checkpoint.text")
        normalized_text = _required(
            str(checkpoint.get("normalized_text") or text),
            "checkpoint.normalized_text",
        )
        started_at_ms = checkpoint.get("started_at_ms")
        ended_at_ms = checkpoint.get("ended_at_ms")
        speaker_id = checkpoint.get("speaker_id")
        speaker_label = checkpoint.get("speaker_label")
        speaker_confidence = checkpoint.get("speaker_confidence")
        source_track = _validated_transcript_source_track(checkpoint.get("source_track"))
        self._persist_paragraph_checkpoint_locked(
            meeting_id, checkpoint_id, final_id, transcript_seq, text, normalized_text, started_at_ms,
            ended_at_ms, now_ms,
        )
        existing_mapping = self._conn.execute(
            "SELECT paragraph_id FROM semantic_paragraph_checkpoints WHERE meeting_id = ? AND checkpoint_id = ?",
            (meeting_id, checkpoint_id),
        ).fetchone()
        if existing_mapping is not None:
            return self._rebuild_semantic_paragraph_locked(
                meeting_id=meeting_id,
                paragraph_id=str(existing_mapping["paragraph_id"]),
                now_ms=now_ms,
            )

        active = self._conn.execute(
            "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? AND status = 'active' "
            "ORDER BY start_ms DESC, paragraph_id DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        should_stabilize = self._stabilize_active_paragraph_locked(
            active, meeting_id, started_at_ms, source_track, now_ms,
        )

        paragraph_id = self._choose_checkpoint_paragraph_locked(
            active, should_stabilize, meeting_id, checkpoint_id, normalized_text, started_at_ms,
            ended_at_ms, speaker_id, speaker_label, speaker_confidence, now_ms,
        )
        return self._append_paragraph_checkpoint_locked(meeting_id, paragraph_id, checkpoint_id, now_ms)

    def _persist_paragraph_checkpoint_locked(
        self, meeting_id, checkpoint_id, final_id, transcript_seq, text, normalized_text, started_at_ms,
        ended_at_ms, now_ms,
    ):
        self._conn.execute(
            "INSERT INTO asr_checkpoints ("
            "meeting_id, checkpoint_id, final_id, transcript_seq, text, normalized_text, "
            "started_at_ms, ended_at_ms, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(meeting_id, checkpoint_id) DO UPDATE SET "
            "text = excluded.text, normalized_text = excluded.normalized_text, "
            "started_at_ms = excluded.started_at_ms, ended_at_ms = excluded.ended_at_ms, "
            "updated_at_ms = excluded.updated_at_ms",
            (
                meeting_id,
                checkpoint_id,
                final_id,
                transcript_seq,
                text,
                normalized_text,
                started_at_ms,
                ended_at_ms,
                now_ms,
                now_ms,
            ),
        )

    def _should_stabilize_paragraph(
        self, started_at_ms, last_checkpoint, active, checkpoint_count, source_track,
    ):
        gap_ms = (
            int(started_at_ms) - int(last_checkpoint["ended_at_ms"])
            if last_checkpoint is not None
            and started_at_ms is not None
            and last_checkpoint["ended_at_ms"] is not None
            else 0
        )
        active_duration_ms = int(active["end_ms"] or active["start_ms"] or 0) - int(
            active["start_ms"] or 0
        )
        active_text = str(active["text"] or "").strip()
        sentence_count = _semantic_sentence_count(active_text)
        has_readable_body = (
            checkpoint_count >= 2
            and active_duration_ms >= SEMANTIC_PARAGRAPH_MIN_DURATION_MS
            and sentence_count >= SEMANTIC_PARAGRAPH_MIN_SENTENCES
        )
        reached_target = (
            checkpoint_count >= 2
            and (
                active_duration_ms >= SEMANTIC_PARAGRAPH_TARGET_MAX_DURATION_MS
                or len(active_text) >= SEMANTIC_PARAGRAPH_TARGET_MAX_CHARACTERS
                or sentence_count >= SEMANTIC_PARAGRAPH_TARGET_MAX_SENTENCES
            )
        )
        reached_hard_limit = (
            checkpoint_count >= 2
            and (
                active_duration_ms >= SEMANTIC_PARAGRAPH_HARD_MAX_DURATION_MS
                or len(active_text) >= SEMANTIC_PARAGRAPH_HARD_MAX_CHARACTERS
            )
        )
        source_track_changed = bool(
            last_checkpoint is not None
            and source_track in DUAL_RECORDING_TRACKS
            and str(last_checkpoint["source_track"] or "") in DUAL_RECORDING_TRACKS
            and source_track != str(last_checkpoint["source_track"])
        )
        should_stabilize = (
            gap_ms >= SEMANTIC_PARAGRAPH_GAP_MS
            or reached_hard_limit
            or has_readable_body
            or (
                active_duration_ms >= SEMANTIC_PARAGRAPH_MIN_DURATION_MS
                and sentence_count > 0
                and reached_target
            )
            # A microphone and system-audio track can contain two different
            # speakers at the same time. Keep those evidence streams in
            # separate paragraphs; exact cross-track duplicates are removed
            # earlier by _find_source_duplicate_locked.
            or source_track_changed
        )
        return should_stabilize

    def _stabilize_active_paragraph_locked(
        self, active, meeting_id, started_at_ms, source_track, now_ms,
    ):
        should_stabilize = False
        if active is not None:
            checkpoint_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM semantic_paragraph_checkpoints "
                    "WHERE meeting_id = ? AND paragraph_id = ?",
                    (meeting_id, active["paragraph_id"]),
                ).fetchone()[0]
            )
            last_checkpoint = self._conn.execute(
                "SELECT c.*, segment.source_track AS source_track, segment.speaker_id AS speaker_id "
                "FROM asr_checkpoints c "
                "JOIN semantic_paragraph_checkpoints pc ON pc.meeting_id = c.meeting_id "
                "AND pc.checkpoint_id = c.checkpoint_id "
                "JOIN transcript_segments segment ON segment.meeting_id = c.meeting_id "
                "AND segment.segment_id = c.checkpoint_id "
                "WHERE pc.meeting_id = ? AND pc.paragraph_id = ? "
                "ORDER BY pc.ordinal DESC LIMIT 1",
                (meeting_id, active["paragraph_id"]),
            ).fetchone()
            should_stabilize = self._should_stabilize_paragraph(
                started_at_ms, last_checkpoint, active, checkpoint_count, source_track,
            )
            if should_stabilize:
                self._conn.execute(
                    "UPDATE semantic_paragraphs SET status = 'stable', updated_at_ms = ? "
                    "WHERE meeting_id = ? AND paragraph_id = ? AND status = 'active'",
                    (now_ms, meeting_id, active["paragraph_id"]),
                )
        return should_stabilize

    def _choose_checkpoint_paragraph_locked(
        self, active, should_stabilize, meeting_id, checkpoint_id, normalized_text, started_at_ms,
        ended_at_ms, speaker_id, speaker_label, speaker_confidence, now_ms,
    ):
        if active is None or should_stabilize:
            paragraph_id = _stable_id("paragraph", meeting_id, checkpoint_id)
            self._conn.execute(
                "INSERT INTO semantic_paragraphs ("
                "meeting_id, paragraph_id, revision, text, start_ms, end_ms, speaker_id, "
                "speaker_label, speaker_confidence, status, created_at_ms, updated_at_ms, projection_version) "
                "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    meeting_id,
                    paragraph_id,
                    normalized_text,
                    started_at_ms,
                    ended_at_ms,
                    speaker_id,
                    speaker_label,
                    speaker_confidence,
                    now_ms,
                    now_ms,
                    SEMANTIC_PARAGRAPH_PROJECTION_VERSION,
                ),
            )
        else:
            paragraph_id = str(active["paragraph_id"])
        return paragraph_id

    def _append_paragraph_checkpoint_locked(self, meeting_id, paragraph_id, checkpoint_id, now_ms):
        ordinal = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(ordinal), -1) + 1 FROM semantic_paragraph_checkpoints "
                "WHERE meeting_id = ? AND paragraph_id = ?",
                (meeting_id, paragraph_id),
            ).fetchone()[0]
        )
        self._conn.execute(
            "INSERT INTO semantic_paragraph_checkpoints (meeting_id, paragraph_id, checkpoint_id, ordinal) "
            "VALUES (?, ?, ?, ?)",
            (meeting_id, paragraph_id, checkpoint_id, ordinal),
        )
        return self._rebuild_semantic_paragraph_locked(
            meeting_id=meeting_id,
            paragraph_id=paragraph_id,
            now_ms=now_ms,
        )

    def _find_source_duplicate_locked(
        self,
        *,
        meeting_id: str,
        source_track: str | None,
        normalized_text: str,
        started_at_ms: int | None,
        ended_at_ms: int | None,
        before_transcript_seq: int | None = None,
    ) -> tuple[sqlite3.Row, float] | None:
        parameters: list[Any]
        if source_track in DUAL_RECORDING_TRACKS:
            candidate_clause = (
                "source_track IN ('microphone', 'system_audio') AND source_track != ?"
            )
            parameters = [meeting_id, source_track]
        elif source_track is None and started_at_ms is not None and ended_at_ms is not None:
            # Recovery replay may lose its source prefix. Exact timing keeps
            # this path narrow enough to preserve legitimate repeated speech.
            candidate_clause = (
                "source_track IN ('microphone', 'system_audio') "
                "AND started_at_ms = ? AND ended_at_ms = ?"
            )
            parameters = [meeting_id, int(started_at_ms), int(ended_at_ms)]
        else:
            return None
        if before_transcript_seq is not None:
            candidate_clause += " AND transcript_seq < ?"
            parameters.append(int(before_transcript_seq))
        candidates = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            f"AND {candidate_clause} AND duplicate_of_segment_id IS NULL "
            "ORDER BY transcript_seq DESC LIMIT 24",
            parameters,
        ).fetchall()
        best: tuple[sqlite3.Row, float] | None = None
        for candidate in candidates:
            if not _source_duplicate_timeline_matches(
                started_at_ms=started_at_ms,
                ended_at_ms=ended_at_ms,
                candidate_started_at_ms=candidate["started_at_ms"],
                candidate_ended_at_ms=candidate["ended_at_ms"],
            ):
                continue
            candidate_text = str(candidate["normalized_text"])
            replay_text = _source_duplicate_text(normalized_text)
            candidate_replay_text = _source_duplicate_text(candidate_text)
            similarity = (
                1.0
                if source_track is None
                and replay_text
                and replay_text == candidate_replay_text
                else _source_duplicate_similarity(normalized_text, candidate_text)
            )
            if similarity < SOURCE_DUPLICATE_MIN_SIMILARITY:
                continue
            if best is None or similarity > best[1]:
                best = (candidate, similarity)
        return best
