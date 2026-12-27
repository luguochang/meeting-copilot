from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..application_schema import fallback_meeting_title
from .projection_utils import _stable_id
from .validation import (
    _required,
    _validated_speaker_confidence,
    _validated_speaker_id,
    _validated_transcript_source_track,
)


@dataclass(frozen=True)
class _TranscriptFinal:
    meeting_id: str
    final_id: str
    segment_id: str
    text: str
    normalized_text: str
    started_at_ms: int | None
    ended_at_ms: int | None
    evidence_hash: str
    now_ms: int
    speaker_id: str | None
    speaker_confidence: float | None
    source_track: str | None
    correlation_id: str | None
    causation_id: str | None
    max_attempts: int
    enqueue_jobs: bool
    enqueue_intelligence: bool
    should_enqueue_answer: bool
    answer_trigger_type: str


@dataclass(frozen=True)
class _FinalJobIds:
    event_id: str
    correction_job_id: str
    suggestion_job_id: str
    answer_job_id: str
    generation_id: str
    answer_generation_id: str


class TranscriptFinalMixin:
    def commit_final_and_enqueue(
        self,
        *,
        meeting_id: str,
        final_id: str,
        segment_id: str,
        text: str,
        normalized_text: str,
        started_at_ms: int | None,
        ended_at_ms: int | None,
        evidence_hash: str,
        now_ms: int,
        speaker_id: str | None = None,
        speaker_confidence: float | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        max_attempts: int = 3,
        enqueue_jobs: bool = True,
        enqueue_intelligence: bool = True,
        source_track: str | None = None,
        enqueue_answer: bool | None = None,
        answer_trigger_type: str = "delta",
    ) -> dict[str, Any]:
        """Commit one final and its derived jobs as a single durable unit."""

        meeting_id = _required(meeting_id, "meeting_id")
        final_id = _required(final_id, "final_id")
        if answer_trigger_type not in {"delta", "discussion"}:
            raise ValueError("unsupported answer trigger type")
        segment_id = _required(segment_id, "segment_id")
        text = _required(text, "text")
        normalized_text = _required(normalized_text, "normalized_text")
        evidence_hash = _required(evidence_hash, "evidence_hash")
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        normalized_speaker_confidence = _validated_speaker_confidence(
            speaker_confidence,
            speaker_id=normalized_speaker_id,
        )
        normalized_source_track = _validated_transcript_source_track(source_track)
        should_enqueue_answer = (
            normalized_source_track == "system_audio"
            if enqueue_answer is None
            else bool(enqueue_answer)
        )
        now_ms = max(0, int(now_ms))
        max_attempts = int(max_attempts)
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        final = _TranscriptFinal(
            meeting_id=meeting_id, final_id=final_id, segment_id=segment_id, text=text, normalized_text=normalized_text,
            started_at_ms=started_at_ms, ended_at_ms=ended_at_ms, evidence_hash=evidence_hash, now_ms=now_ms,
            speaker_id=normalized_speaker_id, speaker_confidence=normalized_speaker_confidence,
            source_track=normalized_source_track, correlation_id=correlation_id, causation_id=causation_id,
            max_attempts=max_attempts, enqueue_jobs=enqueue_jobs, enqueue_intelligence=enqueue_intelligence,
            should_enqueue_answer=should_enqueue_answer, answer_trigger_type=answer_trigger_type,
        )

        ids = self._derive_transcript_job_ids(final)
        return self._commit_validated_final(final, ids)

    def _derive_transcript_job_ids(self, final):
        event_id = _stable_id("evt", final.meeting_id, f"transcript.final:{final.final_id}")
        correction_job_id = _stable_id("job", final.meeting_id, final.final_id, "correction")
        suggestion_job_id = _stable_id("job", final.meeting_id, final.final_id, "suggestion")
        answer_job_id = _stable_id("job", final.meeting_id, final.final_id, "answer")
        generation_id = f"suggestion:{final.meeting_id}:{final.final_id}"
        answer_generation_id = f"answer:{final.meeting_id}:{final.final_id}"
        return _FinalJobIds(event_id, correction_job_id, suggestion_job_id, answer_job_id,
                            generation_id, answer_generation_id)

    def _commit_validated_final(self, final, ids):
        intelligence_job_id: str | None = None

        with self._write_transaction():
            speaker_label = self._ensure_transcript_final_meeting_locked(final)
            existing, created, duplicate_of_segment_id, source_duplicate_similarity = self._match_committed_final_locked(
                final,
            )
            if existing is None:
                transcript_seq, event_seq = self._commit_new_transcript_final_locked(
                    final, duplicate_of_segment_id, source_duplicate_similarity, speaker_label, ids,
                )
            else:
                transcript_seq, event_seq = self._validate_committed_final_replay_locked(
                    existing, final, speaker_label,
                )

            paragraph_projection = self._project_final_paragraph_locked(final, duplicate_of_segment_id)

            effective_enqueue_jobs = final.enqueue_jobs and duplicate_of_segment_id is None
            if effective_enqueue_jobs:
                intelligence_job_id = self._enqueue_final_derivations_locked(
                    final, intelligence_job_id, paragraph_projection, transcript_seq, ids, created,
                )

        return self._committed_final_result(
            created, final, ids, event_seq, transcript_seq, duplicate_of_segment_id,
            source_duplicate_similarity, intelligence_job_id, effective_enqueue_jobs,
        )

    def _committed_final_result(
        self, created, final, ids, event_seq, transcript_seq, duplicate_of_segment_id,
        source_duplicate_similarity, intelligence_job_id, effective_enqueue_jobs,
    ):
        return {
            "created": created,
            "meeting_id": final.meeting_id,
            "segment_id": final.segment_id,
            "final_id": final.final_id,
            "event_id": ids.event_id,
            "event_seq": event_seq,
            "transcript_seq": transcript_seq,
            "source_track": final.source_track,
            "source_duplicate": duplicate_of_segment_id is not None,
            "duplicate_of_segment_id": duplicate_of_segment_id,
            "source_duplicate_similarity": source_duplicate_similarity,
            "job_ids": (
                (
                    {
                        "correction": ids.correction_job_id,
                        **({"intelligence": intelligence_job_id} if intelligence_job_id is not None else {}),
                        **(
                            {"answer": ids.answer_job_id}
                            if final.should_enqueue_answer
                            else {}
                        ),
                    }
                    if self.semantic_projection_mode == "llm_first"
                    else {"correction": ids.correction_job_id,
                          **({"suggestion": ids.suggestion_job_id} if final.enqueue_intelligence else {})}
                )
                if effective_enqueue_jobs
                else {}
            ),
        }

    def _ensure_transcript_final_meeting_locked(self, final):
        self._raise_if_tombstoned_locked(final.meeting_id)
        self._conn.execute(
            "INSERT INTO meetings ("
            "id, state, title, title_source, started_at_ms, latest_seq, revision, created_at_ms, updated_at_ms"
            ") VALUES (?, 'live', ?, 'fallback', ?, 0, 1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "state = CASE WHEN meetings.state = 'ended' THEN meetings.state ELSE 'live' END, "
            "updated_at_ms = excluded.updated_at_ms",
            (final.meeting_id, fallback_meeting_title(final.now_ms), final.started_at_ms, final.now_ms, final.now_ms),
        )
        speaker_label: str | None = None
        if final.speaker_id is not None:
            speaker_row = self._ensure_meeting_speaker_locked(
                meeting_id=final.meeting_id,
                speaker_id=final.speaker_id,
                now_ms=final.now_ms,
            )
            speaker_label = str(speaker_row["speaker_label"])
        return speaker_label

    def _match_committed_final_locked(self, final):
        existing = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND final_id = ?",
            (final.meeting_id, final.final_id),
        ).fetchone()
        created = existing is None
        duplicate_match = (
            self._find_source_duplicate_locked(
                meeting_id=final.meeting_id,
                source_track=final.source_track,
                normalized_text=final.normalized_text,
                started_at_ms=final.started_at_ms,
                ended_at_ms=final.ended_at_ms,
            )
            if existing is None
            else None
        )
        duplicate_of_segment_id = (
            str(duplicate_match[0]["segment_id"])
            if duplicate_match is not None
            else str(existing["duplicate_of_segment_id"])
            if existing is not None and existing["duplicate_of_segment_id"] is not None
            else None
        )
        source_duplicate_similarity = (
            float(duplicate_match[1])
            if duplicate_match is not None
            else float(existing["source_duplicate_similarity"])
            if existing is not None and existing["source_duplicate_similarity"] is not None
            else None
        )
        return existing, created, duplicate_of_segment_id, source_duplicate_similarity

    def _allocate_transcript_sequence_locked(self, final):
        conflicting_segment = self._conn.execute(
            "SELECT final_id FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (final.meeting_id, final.segment_id),
        ).fetchone()
        if conflicting_segment is not None:
            raise ValueError(f"segment_id {final.segment_id!r} already belongs to a different final")
        transcript_seq = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(transcript_seq), 0) + 1 FROM transcript_segments WHERE meeting_id = ?",
                (final.meeting_id,),
            ).fetchone()[0]
        )
        return transcript_seq

    def _commit_new_transcript_final_locked(
        self, final, duplicate_of_segment_id, source_duplicate_similarity, speaker_label, ids,
    ):
        transcript_seq = self._allocate_transcript_sequence_locked(final)
        self._insert_transcript_final_locked(
            final, transcript_seq, duplicate_of_segment_id, source_duplicate_similarity,
            speaker_label,
        )
        payload, event_seq = self._publish_transcript_final_locked(
            final, transcript_seq, duplicate_of_segment_id, source_duplicate_similarity,
            speaker_label,
        )
        self._record_final_input_coverage_locked(
            duplicate_of_segment_id, final, event_seq, transcript_seq,
        )
        if duplicate_of_segment_id is None:
            self._invalidate_review_sources_locked(
                meeting_id=final.meeting_id, now_ms=final.now_ms, source_id=ids.event_id,
            )
            self._update_meeting_state_locked(
                meeting_id=final.meeting_id,
                segments=[payload],
                now_ms=final.now_ms,
                causation_id=ids.event_id,
            )
        return transcript_seq, event_seq

    def _validate_committed_final_replay_locked(self, existing, final, speaker_label):
        transcript_seq = int(existing["transcript_seq"])
        event_row = self._conn.execute(
            "SELECT seq FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
            (final.meeting_id, f"transcript.final:{final.final_id}"),
        ).fetchone()
        if event_row is None:
            raise RuntimeError("committed transcript final is missing its outbox event")
        event_seq = int(event_row["seq"])
        expected = {
            "segment_id": final.segment_id,
            "text": final.text,
            "normalized_text": final.normalized_text,
            "started_at_ms": final.started_at_ms,
            "ended_at_ms": final.ended_at_ms,
            "source_track": final.source_track,
            "speaker_id": final.speaker_id,
            "speaker_label": speaker_label,
            "speaker_confidence": final.speaker_confidence,
            "evidence_hash": final.evidence_hash,
        }
        conflicts = {key: (existing[key], value) for key, value in expected.items() if existing[key] != value}
        if conflicts:
            raise ValueError(f"final_id {final.final_id!r} was retried with conflicting content: {conflicts}")
        return transcript_seq, event_seq

    def _project_final_paragraph_locked(self, final, duplicate_of_segment_id):
        checkpoint_row = (
            self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (final.meeting_id, final.segment_id),
            ).fetchone()
            if duplicate_of_segment_id is None
            else None
        )
        paragraph_projection: dict[str, Any] | None = None
        if checkpoint_row is not None:
            paragraph_projection = self._project_semantic_paragraph_locked(
                meeting_id=final.meeting_id,
                checkpoint={
                    "segment_id": checkpoint_row["segment_id"],
                    "final_id": checkpoint_row["final_id"],
                    "transcript_seq": checkpoint_row["transcript_seq"],
                    "text": checkpoint_row["text"],
                    "normalized_text": checkpoint_row["normalized_text"],
                    "started_at_ms": checkpoint_row["started_at_ms"],
                    "ended_at_ms": checkpoint_row["ended_at_ms"],
                    "speaker_id": checkpoint_row["speaker_id"],
                    "speaker_label": checkpoint_row["speaker_label"],
                    "speaker_confidence": checkpoint_row["speaker_confidence"],
                    "source_track": checkpoint_row["source_track"],
                },
                now_ms=final.now_ms,
            )
        return paragraph_projection
