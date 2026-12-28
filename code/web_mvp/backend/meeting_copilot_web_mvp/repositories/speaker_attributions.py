from __future__ import annotations

from typing import Any

from .errors import SpeakerAttributionConflict, SpeakerAttributionRevisionConflict, SpeakerLabelConflict
from .validation import (
    _required,
    _validated_speaker_confidence,
    _validated_speaker_id,
    _validated_speaker_label,
)


class SpeakerAttributionMixin:
    def apply_segment_speaker_attribution(
        self,
        *,
        meeting_id: str,
        run_id: str,
        segment_id: str,
        attribution_revision: int,
        speaker_id: str | None,
        confidence: float | None,
        source: str,
        reason: str,
        now_ms: int,
    ) -> dict[str, Any]:
        """Persist an attribution and advance only the segment speaker projection."""

        meeting_id = _required(meeting_id, "meeting_id")
        run_id = _required(run_id, "run_id")
        segment_id = _required(segment_id, "segment_id")
        attribution_revision = self._require_attribution_revision(attribution_revision)
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        normalized_confidence = _validated_speaker_confidence(
            confidence,
            speaker_id=normalized_speaker_id,
        )
        source = _required(source, "source")
        reason = _required(reason, "reason")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            current_revision = self._require_speaker_attribution_target_locked(
                meeting_id, run_id, segment_id, attribution_revision,
            )
            speaker_label = self._attribution_speaker_label_locked(
                normalized_speaker_id, meeting_id, now_ms,
            )
            existing = self._conn.execute(
                "SELECT * FROM speaker_attributions WHERE meeting_id = ? AND segment_id = ? "
                "AND attribution_revision = ?",
                (meeting_id, segment_id, attribution_revision),
            ).fetchone()
            early_result = self._existing_attribution_replay(
                run_id, normalized_speaker_id, normalized_confidence, source, reason, existing,
                attribution_revision, current_revision,
            )
            if early_result is not None:
                return early_result
            self._write_segment_speaker_locked(
                existing, meeting_id, segment_id, attribution_revision, run_id, normalized_speaker_id,
                normalized_confidence, source, reason, now_ms, speaker_label,
            )
            self._append_speaker_revision_event_locked(
                segment_id, attribution_revision, meeting_id, now_ms, run_id, normalized_speaker_id,
                speaker_label, normalized_confidence, source, reason,
            )
            stored = self._conn.execute(
                "SELECT * FROM speaker_attributions WHERE meeting_id = ? AND segment_id = ? "
                "AND attribution_revision = ?",
                (meeting_id, segment_id, attribution_revision),
            ).fetchone()
        return self._speaker_attribution_dict(stored)

    def _require_speaker_attribution_target_locked(
        self, meeting_id, run_id, segment_id, attribution_revision,
    ):
        self._raise_if_tombstoned_locked(meeting_id)
        if self._conn.execute(
            "SELECT 1 FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
            (meeting_id, run_id),
        ).fetchone() is None:
            raise KeyError(f"speaker run not found: {meeting_id}/{run_id}")
        segment = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (meeting_id, segment_id),
        ).fetchone()
        if segment is None:
            raise KeyError(f"transcript segment not found: {meeting_id}/{segment_id}")
        current_revision = int(segment["speaker_attribution_revision"] or 0)
        if attribution_revision < current_revision:
            raise SpeakerAttributionRevisionConflict(
                f"speaker attribution is stale: {attribution_revision} < {current_revision}"
            )
        return current_revision

    def _attribution_speaker_label_locked(self, normalized_speaker_id, meeting_id, now_ms):
        if normalized_speaker_id is not None:
            speaker_row = self._ensure_meeting_speaker_locked(
                meeting_id=meeting_id,
                speaker_id=normalized_speaker_id,
                now_ms=now_ms,
            )
            speaker_label = str(speaker_row["speaker_label"])
        else:
            speaker_label = None
        return speaker_label

    def _existing_attribution_replay(
        self, run_id, normalized_speaker_id, normalized_confidence, source, reason, existing,
        attribution_revision, current_revision,
    ):
        identity = {
            "run_id": run_id,
            "speaker_id": normalized_speaker_id,
            "confidence": normalized_confidence,
            "source": source,
            "reason": reason,
        }
        if existing is not None:
            conflicts = {
                key: (existing[key], value)
                for key, value in identity.items()
                if existing[key] != value
            }
            if conflicts:
                raise SpeakerAttributionConflict(
                    f"speaker attribution was replayed with conflicting fields: {conflicts}"
                )
            if attribution_revision == current_revision:
                return self._speaker_attribution_dict(existing)
        elif attribution_revision == current_revision:
            raise SpeakerAttributionConflict(
                "current speaker attribution is missing its durable history row"
            )
        return None

    def _write_segment_speaker_locked(
        self, existing, meeting_id, segment_id, attribution_revision, run_id, normalized_speaker_id,
        normalized_confidence, source, reason, now_ms, speaker_label,
    ):
        if existing is None:
            self._conn.execute(
                "INSERT INTO speaker_attributions ("
                "meeting_id, segment_id, attribution_revision, run_id, speaker_id, confidence, "
                "source, reason, created_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    meeting_id,
                    segment_id,
                    attribution_revision,
                    run_id,
                    normalized_speaker_id,
                    normalized_confidence,
                    source,
                    reason,
                    now_ms,
                ),
            )
        self._conn.execute(
            "UPDATE transcript_segments SET speaker_id = ?, speaker_label = ?, speaker_confidence = ?, "
            "speaker_attribution_revision = ?, speaker_attribution_source = ?, "
            "speaker_attribution_reason = ?, updated_at_ms = MAX(updated_at_ms, ?) "
            "WHERE meeting_id = ? AND segment_id = ? AND speaker_attribution_revision < ?",
            (
                normalized_speaker_id,
                speaker_label,
                normalized_confidence,
                attribution_revision,
                source,
                reason,
                now_ms,
                meeting_id,
                segment_id,
                attribution_revision,
            ),
        )

    def _append_speaker_revision_event_locked(
        self, segment_id, attribution_revision, meeting_id, now_ms, run_id, normalized_speaker_id,
        speaker_label, normalized_confidence, source, reason,
    ):
        event_idempotency_key = f"transcript.segment.speaker_revised:{segment_id}:{attribution_revision}"
        event_row = self._conn.execute(
            "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
            (meeting_id, event_idempotency_key),
        ).fetchone()
        if event_row is None:
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="transcript.segment.speaker_revised",
                aggregate_type="transcript_segment",
                aggregate_id=segment_id,
                occurred_at_ms=now_ms,
                idempotency_key=event_idempotency_key,
                payload={
                    "meeting_id": meeting_id,
                    "segment_id": segment_id,
                    "attribution_revision": attribution_revision,
                    "run_id": run_id,
                    "speaker_id": normalized_speaker_id,
                    "speaker_label": speaker_label,
                    "speaker_confidence": normalized_confidence,
                    "source": source,
                    "reason": reason,
                },
                correlation_id=run_id,
            )

    def _require_attribution_revision(self, attribution_revision):
        if isinstance(attribution_revision, bool):
            raise SpeakerAttributionRevisionConflict("speaker attribution is stale: invalid revision")
        try:
            attribution_revision = int(attribution_revision)
        except (TypeError, ValueError) as exc:
            raise SpeakerAttributionRevisionConflict("speaker attribution is stale: invalid revision") from exc
        if attribution_revision <= 0:
            raise SpeakerAttributionRevisionConflict(
                f"speaker attribution is stale: {attribution_revision}"
            )
        return attribution_revision

    def list_meeting_speakers(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if (
                self._conn.execute(
                    "SELECT 1 FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                is None
            ):
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT * FROM meeting_speakers WHERE meeting_id = ? ORDER BY ordinal",
                (meeting_id,),
            ).fetchall()
        return {
            "meeting_id": meeting_id,
            "speakers": [self._speaker_dict(row) for row in rows],
        }

    def rename_meeting_speaker(
        self,
        *,
        meeting_id: str,
        speaker_id: str,
        speaker_label: str,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        if normalized_speaker_id is None:
            raise ValueError("speaker_id must not be empty")
        normalized_label = _validated_speaker_label(speaker_label)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
                (meeting_id, normalized_speaker_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"speaker not found: {meeting_id}/{normalized_speaker_id}")
            label_owner = self._conn.execute(
                "SELECT speaker_id FROM meeting_speakers WHERE meeting_id = ? "
                "AND speaker_label = ? AND speaker_id != ?",
                (meeting_id, normalized_label, normalized_speaker_id),
            ).fetchone()
            if label_owner is not None:
                raise SpeakerLabelConflict("speaker_label is already used by another speaker in this meeting")
            self._conn.execute(
                "UPDATE meeting_speakers SET speaker_label = ?, label_source = 'user', label_locked = 1, "
                "updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND speaker_id = ?",
                (normalized_label, now_ms, meeting_id, normalized_speaker_id),
            )
            segment_result = self._conn.execute(
                "UPDATE transcript_segments SET speaker_label = ?, updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND speaker_id = ?",
                (normalized_label, now_ms, meeting_id, normalized_speaker_id),
            )
            paragraph_result = self._conn.execute(
                "UPDATE semantic_paragraphs SET speaker_label = ?, updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND speaker_id = ?",
                (normalized_label, now_ms, meeting_id, normalized_speaker_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
                (meeting_id, normalized_speaker_id),
            ).fetchone()
        result = self._speaker_dict(updated)
        result["backfilled_segment_count"] = int(segment_result.rowcount)
        result["backfilled_paragraph_count"] = int(paragraph_result.rowcount)
        return result
