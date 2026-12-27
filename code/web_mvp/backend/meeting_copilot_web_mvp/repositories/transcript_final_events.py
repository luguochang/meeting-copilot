from __future__ import annotations


class TranscriptFinalEventMixin:
    def _insert_transcript_final_locked(
        self, final, transcript_seq, duplicate_of_segment_id, source_duplicate_similarity, speaker_label,
    ):
        self._conn.execute(
            "INSERT INTO transcript_segments ("
            "meeting_id, segment_id, final_id, transcript_seq, text, "
            "normalized_text, started_at_ms, ended_at_ms, source_track, "
            "duplicate_of_segment_id, source_duplicate_similarity, speaker_id, speaker_label, "
            "speaker_confidence, revision, evidence_hash, correction_status, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
            (
                final.meeting_id,
                final.segment_id,
                final.final_id,
                transcript_seq,
                final.text,
                final.normalized_text,
                final.started_at_ms,
                final.ended_at_ms,
                final.source_track,
                duplicate_of_segment_id,
                source_duplicate_similarity,
                final.speaker_id,
                speaker_label,
                final.speaker_confidence,
                final.evidence_hash,
                "no_change" if duplicate_of_segment_id is not None else "pending",
                final.now_ms,
                final.now_ms,
            ),
        )

    def _publish_transcript_final_locked(
        self, final, transcript_seq, duplicate_of_segment_id, source_duplicate_similarity, speaker_label,
    ):
        payload = {
            "segment_id": final.segment_id,
            "final_id": final.final_id,
            "transcript_seq": transcript_seq,
            "text": final.text,
            "normalized_text": final.normalized_text,
            "started_at_ms": final.started_at_ms,
            "ended_at_ms": final.ended_at_ms,
            "source_track": final.source_track,
            "duplicate_of_segment_id": duplicate_of_segment_id,
            "source_duplicate_similarity": source_duplicate_similarity,
            "speaker_id": final.speaker_id,
            "speaker_label": speaker_label,
            "speaker_confidence": final.speaker_confidence,
            "revision": 1,
            "evidence_hash": final.evidence_hash,
        }
        event_seq = self._append_event_locked(
            meeting_id=final.meeting_id,
            event_type=(
                "transcript.segment.source_duplicate"
                if duplicate_of_segment_id is not None
                else "transcript.segment.finalized"
            ),
            aggregate_type="transcript_segment",
            aggregate_id=final.segment_id,
            occurred_at_ms=final.now_ms,
            idempotency_key=f"transcript.final:{final.final_id}",
            payload=payload,
            correlation_id=final.correlation_id,
            causation_id=final.causation_id,
        )
        return payload, event_seq

    def _record_final_input_coverage_locked(
        self, duplicate_of_segment_id, final, event_seq, transcript_seq,
    ):
        if duplicate_of_segment_id is None:
            coverage_status = "pending" if final.enqueue_intelligence else "excluded"
            coverage_reason = None if final.enqueue_intelligence else "legacy_analysis_disabled"
        else:
            coverage_status = "excluded"
            coverage_reason = "source_duplicate"
        self._conn.execute(
            "INSERT OR IGNORE INTO intelligence_input_coverage ("
            "meeting_id, event_seq, segment_id, revision, status, failure_reason, "
            "input_transcript_seq, input_text_hash, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?)",
            (
                final.meeting_id,
                event_seq,
                final.segment_id,
                coverage_status,
                coverage_reason,
                transcript_seq,
                final.evidence_hash,
                final.now_ms,
                final.now_ms,
            ),
        )
