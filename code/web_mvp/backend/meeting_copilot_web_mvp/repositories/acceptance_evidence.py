from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Any, Mapping, NamedTuple

from .projection_utils import _json_dump, transcript_evidence_hash
from .validation import _required


class _AcceptanceHighWaterMarks(NamedTuple):
    meeting_row: sqlite3.Row
    event_high_water_mark: int
    transcript_high_water_mark: int
    canonical_total: int


class _AcceptanceRecords(NamedTuple):
    segment_truncated: bool
    event_truncated: bool
    segments: list[dict[str, Any]]
    events: list[dict[str, Any]]
    live_session: dict[str, Any] | None
    usage: list[dict[str, Any]]


class _AcceptanceHashes(NamedTuple):
    job_state: list[dict[str, Any]]
    event_sha256: str
    transcript_segments_sha256: str
    live_session_sha256: str | None
    usage_sha256: str
    job_state_sha256: str


class AcceptanceEvidenceMixin:

    def capture_acceptance_evidence(
        self,
        meeting_id: str,
        *,
        max_segments: int = 10_000,
        max_events: int = 10_000,
    ) -> dict[str, Any]:
        """Capture one revision-pinned acceptance view in a SQLite read transaction.

        The live-session and usage tables share the application database but
        are normally read through separate repository connections. Reading
        them here prevents an evidence exporter from combining different
        event, transcript, session, and usage revisions.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        max_segments = int(max_segments)
        max_events = int(max_events)
        if not 1 <= max_segments <= 100_000:
            raise ValueError("max_segments must be between 1 and 100000")
        if not 1 <= max_events <= 100_000:
            raise ValueError("max_events must be between 1 and 100000")
        captured_at_ms = time.time_ns() // 1_000_000

        with self._lock:
            if self._closed:
                raise RuntimeError("V2Persistence is closed")
            owns_transaction = not self._conn.in_transaction
            if owns_transaction:
                self._conn.execute("BEGIN")
            try:
                marks = self._acceptance_high_water_marks_locked(meeting_id)
                segment_rows, event_rows, live_row = self._acceptance_transcript_rows_locked(
                    meeting_id, marks, max_segments, max_events,
                )
                usage_high_water_id, usage_rows = self._acceptance_usage_rows_locked(meeting_id)
                snapshot = self.get_snapshot(
                    meeting_id,
                    segment_limit=min(max_segments, 1_000),
                )
                transcript_state = self._canonical_transcript_state_locked(meeting_id)
            except BaseException:
                if owns_transaction and self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                if owns_transaction:
                    self._conn.execute("COMMIT")

        records = self._acceptance_export_records(
            segment_rows, max_segments, event_rows, max_events, live_row, usage_rows,
        )

        consistency_errors = self._acceptance_consistency_errors(snapshot, marks, records, meeting_id)

        return self._build_acceptance_capture(
            snapshot, records, captured_at_ms, meeting_id, marks, transcript_state, live_row, usage_high_water_id,
            consistency_errors,
        )

    def _acceptance_high_water_marks_locked(self, meeting_id):
        meeting_row = self._conn.execute(
            "SELECT * FROM meetings WHERE id = ?",
            (meeting_id,),
        ).fetchone()
        if meeting_row is None:
            raise KeyError(f"meeting not found: {meeting_id}")
        event_high_water_mark = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM meeting_events WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()[0]
        )
        transcript_high_water_mark = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(transcript_seq), 0) FROM transcript_segments "
                "WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()[0]
        )
        canonical_total = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL",
                (meeting_id,),
            ).fetchone()[0]
        )
        return _AcceptanceHighWaterMarks(
            meeting_row, event_high_water_mark, transcript_high_water_mark, canonical_total,
        )

    def _acceptance_transcript_rows_locked(
        self, meeting_id, marks: _AcceptanceHighWaterMarks, max_segments, max_events,
    ):
        segment_rows = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            "AND transcript_seq <= ? ORDER BY transcript_seq LIMIT ?",
            (meeting_id, marks.transcript_high_water_mark, max_segments + 1),
        ).fetchall()
        event_rows = self._conn.execute(
            "SELECT * FROM meeting_events WHERE meeting_id = ? AND seq <= ? "
            "ORDER BY seq LIMIT ?",
            (meeting_id, marks.event_high_water_mark, max_events + 1),
        ).fetchall()
        live_row = self._conn.execute(
            "SELECT record_json, last_activity_ms FROM asr_live_sessions WHERE session_id = ?",
            (meeting_id,),
        ).fetchone()
        return segment_rows, event_rows, live_row

    def _acceptance_usage_rows_locked(self, meeting_id):
        usage_high_water_id = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM llm_usage_ledger WHERE session_id = ?",
                (meeting_id,),
            ).fetchone()[0]
        )
        usage_rows = self._conn.execute(
            "SELECT id, session_id, purpose, provider, model, prompt_tokens, "
            "completion_tokens, total_tokens, timestamp_ms FROM llm_usage_ledger "
            "WHERE session_id = ? AND id <= ? ORDER BY id",
            (meeting_id, usage_high_water_id),
        ).fetchall()
        return usage_high_water_id, usage_rows

    def _acceptance_export_records(self, segment_rows, max_segments, event_rows, max_events, live_row, usage_rows):
        segment_truncated = len(segment_rows) > max_segments
        event_truncated = len(event_rows) > max_events
        segments = [self._segment_dict(row) for row in segment_rows[:max_segments]]
        events = [self._event_dict(row) for row in event_rows[:max_events]]
        live_session = json.loads(live_row["record_json"]) if live_row is not None else None
        usage = [
            {
                "id": int(row["id"]),
                "session_id": row["session_id"],
                "purpose": row["purpose"],
                "provider": row["provider"],
                "model": row["model"],
                "prompt_tokens": int(row["prompt_tokens"]),
                "completion_tokens": int(row["completion_tokens"]),
                "total_tokens": int(row["total_tokens"]),
                "timestamp_ms": int(row["timestamp_ms"]),
            }
            for row in usage_rows
        ]
        return _AcceptanceRecords(segment_truncated, event_truncated, segments, events, live_session, usage)

    def _check_acceptance_high_water_marks(
        self, snapshot, marks: _AcceptanceHighWaterMarks, records: _AcceptanceRecords,
    ):
        consistency_errors: list[str] = []
        if int(snapshot.get("last_seq") or 0) != marks.event_high_water_mark:
            consistency_errors.append("snapshot_event_high_water_mismatch")
        if int(marks.meeting_row["latest_seq"] or 0) != marks.event_high_water_mark:
            consistency_errors.append("meeting_event_high_water_mismatch")
        canonical_segments = [
            segment for segment in records.segments if segment.get("duplicate_of_segment_id") is None
        ]
        snapshot_transcript_total = int((snapshot.get("transcript_page") or {}).get("total") or 0)
        # ``get_snapshot`` intentionally caps its inline segment window at
        # 1,000 rows.  The atomic capture may request a larger bounded export,
        # so compare the page's authoritative total with the database view and
        # only require the captured rows to be complete when no truncation was
        # requested.
        if snapshot_transcript_total != marks.canonical_total:
            consistency_errors.append("snapshot_transcript_count_mismatch")
        if not records.segment_truncated and len(canonical_segments) != marks.canonical_total:
            consistency_errors.append("captured_transcript_count_mismatch")
        return consistency_errors

    def _index_acceptance_transcript_events(
        self, records: _AcceptanceRecords, consistency_errors, event_high_water_mark,
    ):
        # A pinned transaction prevents torn reads, but the capture must also
        # prove that the event-sourced transcript and current segment table
        # describe the same revisions.  The latest finalized/revised event is
        # authoritative for text fields; speaker-only revisions intentionally
        # do not replace that payload.
        initial_transcript_events: dict[str, Mapping[str, Any]] = {}
        latest_transcript_events: dict[str, Mapping[str, Any]] = {}
        event_sequences: list[int] = []
        for event in records.events:
            try:
                event_sequences.append(int(event.get("seq") or 0))
            except (TypeError, ValueError, OverflowError):
                consistency_errors.append("event_sequence_invalid")
            event_type = str(event.get("type") or "")
            if event_type not in {
                "transcript.segment.finalized",
                "transcript.segment.revised",
                "transcript.segment.source_duplicate",
            }:
                continue
            payload = event.get("payload")
            if not isinstance(payload, Mapping):
                consistency_errors.append("transcript_event_payload_invalid")
                continue
            segment_id = str(
                payload.get("segment_id") or event.get("aggregate_id") or ""
            ).strip()
            if not segment_id:
                consistency_errors.append("transcript_event_segment_id_missing")
                continue
            if event_type in {
                "transcript.segment.finalized",
                "transcript.segment.source_duplicate",
            }:
                initial_transcript_events.setdefault(segment_id, payload)
            latest_transcript_events[segment_id] = payload
        if not records.event_truncated and event_sequences != list(
            range(1, event_high_water_mark + 1)
        ):
            consistency_errors.append("event_sequence_not_contiguous")
        return initial_transcript_events, latest_transcript_events

    def _check_acceptance_segment_evidence(self, segments, consistency_errors, latest_transcript_events):
        for segment in segments:
            segment_id = str(segment.get("segment_id") or "")
            normalized_text = str(segment.get("normalized_text") or "").strip()
            if not normalized_text:
                consistency_errors.append(
                    f"segment_missing_normalized_text:{segment_id}"
                )
                continue
            expected_hash = transcript_evidence_hash(
                segment_id,
                normalized_text,
            )
            if str(segment.get("evidence_hash") or "") != expected_hash:
                consistency_errors.append(
                    f"segment_evidence_hash_mismatch:{segment_id}"
                )
            event_payload = latest_transcript_events.get(segment_id)
            if event_payload is None:
                consistency_errors.append(f"segment_event_missing:{segment_id}")
                continue
            for field in (
                "segment_id",
                "transcript_seq",
                "revision",
                "evidence_hash",
                "normalized_text",
            ):
                if event_payload.get(field) != segment.get(field):
                    consistency_errors.append(
                        f"segment_event_{field}_mismatch:{segment_id}"
                    )

    def _check_acceptance_live_finals(
        self, records: _AcceptanceRecords, meeting_id, consistency_errors, initial_transcript_events,
    ):
        if records.live_session is not None:
            if str(records.live_session.get("session_id") or "") != meeting_id:
                consistency_errors.append("live_session_meeting_id_mismatch")
            segments_by_id = {
                str(segment.get("segment_id") or ""): segment
                for segment in records.segments
                if str(segment.get("segment_id") or "")
            }
            for live_event in records.live_session.get("events") or []:
                if not isinstance(live_event, Mapping):
                    continue
                event_type = str(live_event.get("event_type") or "")
                if event_type not in {"final", "transcript_final"}:
                    continue
                payload = live_event.get("payload")
                payload = payload if isinstance(payload, Mapping) else live_event
                if payload.get("authoritative") is False:
                    continue
                segment_id = str(payload.get("segment_id") or "").strip()
                live_text = str(
                    payload.get("normalized_text") or payload.get("text") or ""
                ).strip()
                if not segment_id or not live_text:
                    continue
                durable_segment = segments_by_id.get(segment_id)
                if durable_segment is None:
                    consistency_errors.append(
                        f"live_session_segment_missing:{segment_id}"
                    )
                    continue
                # The live final is the initial locally refined canonical
                # observation. Later correction events update the durable
                # canonical text, while raw ``text`` may predate local
                # refinement. Compare the live observation with its initial
                # finalized event; the latest revision is verified separately.
                initial_payload = initial_transcript_events.get(segment_id, {})
                initial_text = str(
                    initial_payload.get("normalized_text")
                    or initial_payload.get("text")
                    or durable_segment.get("correction_before_text")
                    or durable_segment.get("normalized_text")
                    or durable_segment.get("text")
                    or ""
                ).strip()
                if initial_text != live_text:
                    consistency_errors.append(
                        f"live_session_segment_text_mismatch:{segment_id}"
                    )

    def _acceptance_content_hashes(self, snapshot, records: _AcceptanceRecords):
        job_state = list(snapshot.get("jobs") or [])
        event_sha256 = hashlib.sha256(_json_dump(records.events).encode("utf-8")).hexdigest()
        transcript_segments_sha256 = hashlib.sha256(
            _json_dump(records.segments).encode("utf-8")
        ).hexdigest()
        live_session_sha256 = (
            hashlib.sha256(_json_dump(records.live_session).encode("utf-8")).hexdigest()
            if records.live_session is not None
            else None
        )
        usage_sha256 = hashlib.sha256(_json_dump(records.usage).encode("utf-8")).hexdigest()
        job_state_sha256 = hashlib.sha256(
            _json_dump(job_state).encode("utf-8")
        ).hexdigest()
        return _AcceptanceHashes(
            job_state, event_sha256, transcript_segments_sha256, live_session_sha256, usage_sha256,
            job_state_sha256,
        )

    def _acceptance_lineage_fields(
        self, marks: _AcceptanceHighWaterMarks, transcript_state, hashes: _AcceptanceHashes, records:
        _AcceptanceRecords, live_row, usage_high_water_id,
    ):
        return {
            "lineage": {
                "meeting_revision": int(marks.meeting_row["revision"]),
                "event_high_water_mark": marks.event_high_water_mark,
                "transcript_high_water_mark": marks.transcript_high_water_mark,
                "transcript_revision": int(transcript_state["revision"]),
                "transcript_sha256": str(transcript_state["hash"]),
                "transcript_segments_sha256": hashes.transcript_segments_sha256,
                "event_count": len(records.events),
                "event_sha256": hashes.event_sha256,
                "live_session_last_activity_ms": (
                    int(live_row["last_activity_ms"])
                    if live_row is not None
                    and live_row["last_activity_ms"] is not None
                    else None
                ),
                "live_session_sha256": hashes.live_session_sha256,
                "usage_high_water_id": usage_high_water_id,
                "usage_count": len(records.usage),
                "usage_sha256": hashes.usage_sha256,
                "job_count": len(hashes.job_state),
                "job_state_sha256": hashes.job_state_sha256,
            },
        }

    def _seal_acceptance_capture(self, capture):
        # ``captured_at_ms`` records when the exporter observed the pinned
        # view, but it is not part of the view's identity.  Excluding that
        # volatile lineage field makes repeated exports of an unchanged
        # database revision byte-for-byte verifiable while retaining the
        # timestamp in the returned artifact for audit context.
        hash_payload = dict(capture)
        hash_payload.pop("captured_at_ms", None)
        capture["capture_sha256"] = hashlib.sha256(
            _json_dump(hash_payload).encode("utf-8")
        ).hexdigest()
        return capture

    def _acceptance_consistency_errors(
        self, snapshot, marks: _AcceptanceHighWaterMarks, records: _AcceptanceRecords, meeting_id,
    ):
        consistency_errors = self._check_acceptance_high_water_marks(snapshot, marks, records)

        initial_transcript_events, latest_transcript_events = self._index_acceptance_transcript_events(
            records, consistency_errors, marks.event_high_water_mark,
        )

        self._check_acceptance_segment_evidence(records.segments, consistency_errors, latest_transcript_events)

        self._check_acceptance_live_finals(records, meeting_id, consistency_errors, initial_transcript_events)
        if records.segment_truncated:
            consistency_errors.append("segment_export_truncated")
        if records.event_truncated:
            consistency_errors.append("event_export_truncated")
        return consistency_errors

    def _build_acceptance_capture(
        self, snapshot, records: _AcceptanceRecords, captured_at_ms, meeting_id, marks: _AcceptanceHighWaterMarks,
        transcript_state, live_row, usage_high_water_id, consistency_errors,
    ):
        hashes = self._acceptance_content_hashes(snapshot, records)

        capture = {
            "schema_version": "meeting_copilot.acceptance_evidence.v1",
            "captured_at_ms": captured_at_ms,
            "meeting_id": meeting_id,
            **self._acceptance_lineage_fields(marks, transcript_state, hashes, records, live_row, usage_high_water_id),
            "snapshot": snapshot,
            "transcript": {
                "segments": records.segments,
                "segment_count": len(records.segments),
            },
            "events": records.events,
            "live_session": records.live_session,
            "usage_ledger": records.usage,
            "consistency": {
                "acceptance_eligible": not consistency_errors,
                "errors": consistency_errors,
            },
        }
        return self._seal_acceptance_capture(capture)
