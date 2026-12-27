from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from ..application_schema import fallback_meeting_title
from .validation import _required, _validated_title, _validated_title_source


class MeetingStoreMixin:
    def create_meeting(
        self,
        *,
        meeting_id: str,
        title: str | None,
        now_ms: int,
        title_source: str | None = None,
        material_set_id: str | None = None,
        expected_material_set_revision: int | None = None,
        idempotency_key: str | None = None,
        creation_fingerprint: str | None = None,
        storage_preflight: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        normalized_title = _validated_title(title) if str(title or "").strip() else fallback_meeting_title(now_ms)
        normalized_source = _validated_title_source(
            title_source or ("user" if str(title or "").strip() else "fallback")
        )
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if idempotency_key:
                receipt = self.get_meeting_creation_receipt(idempotency_key, creation_fingerprint or "")
                if receipt is not None:
                    return {**receipt["meeting"], "material_set": receipt.get("material_set"), "creation_replayed": True}
            meeting = self._insert_meeting_locked(meeting_id, now_ms, normalized_title, normalized_source)
            material_set = None
            if material_set_id is not None:
                from ..meeting_materials import bind_material_set
                material_set = bind_material_set(self._conn, material_set_id, meeting_id,
                                                expected_revision=expected_material_set_revision, now_ms=now_ms)
            if idempotency_key:
                self._append_event_locked(meeting_id=meeting_id, event_type="meeting.creation.accepted", aggregate_type="meeting",
                                          aggregate_id=meeting_id, occurred_at_ms=now_ms, idempotency_key=idempotency_key,
                                          payload={"request_fingerprint": creation_fingerprint, "meeting": meeting,
                                                   "material_set": material_set, "storage_preflight": dict(storage_preflight or {})}, correlation_id=meeting_id)
            return {**meeting, **({"material_set": material_set} if material_set is not None else {})}

    def _insert_meeting_locked(self, meeting_id, now_ms, normalized_title, normalized_source):
        result = self._conn.execute(
            "INSERT OR IGNORE INTO meetings ("
            "id, state, title, title_source, started_at_ms, latest_seq, revision, "
            "created_at_ms, updated_at_ms"
            ") VALUES (?, 'live', ?, ?, ?, 0, 1, ?, ?)",
            (meeting_id, normalized_title, normalized_source, now_ms, now_ms, now_ms),
        )
        self._initialize_new_meeting_locked(
            result, meeting_id, now_ms, normalized_title, normalized_source,
        )
        row = self._conn.execute(
            "SELECT * FROM meetings WHERE id = ?",
            (meeting_id,),
        ).fetchone()
        return self._meeting_dict(row)

    def _initialize_new_meeting_locked(
        self, result, meeting_id, now_ms, normalized_title, normalized_source,
    ):
        if result.rowcount == 1:
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.started",
                aggregate_type="meeting",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key="meeting.started",
                payload={
                    "meeting_id": meeting_id,
                    "state": "live",
                    "title": normalized_title,
                    "title_source": normalized_source,
                    "started_at_ms": now_ms,
                },
                correlation_id=meeting_id,
            )

    def get_meeting_creation_receipt(self, idempotency_key: str, fingerprint: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT meeting_id,payload_json FROM meeting_events WHERE type='meeting.creation.accepted' AND idempotency_key=? LIMIT 1", (idempotency_key,)).fetchone()
            if row is None:
                return None
            payload = json.loads(row["payload_json"] or "{}")
            if payload.get("request_fingerprint") != fingerprint:
                raise RuntimeError("meeting creation idempotency conflict")
            self._raise_if_tombstoned_locked(row["meeting_id"])
            if self._conn.execute("SELECT 1 FROM meetings WHERE id=?", (row["meeting_id"],)).fetchone() is None:
                raise KeyError("meeting creation result is unavailable")
            return payload

    def update_meeting_title(
        self,
        *,
        meeting_id: str,
        title: str,
        title_source: str,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_title = _validated_title(title)
        normalized_source = _validated_title_source(title_source)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            if row is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            if normalized_source == "ai" and row["title_source"] == "user":
                return {**self._meeting_dict(row), "updated": False}
            if row["title"] == normalized_title and row["title_source"] == normalized_source:
                return {**self._meeting_dict(row), "updated": False}
            self._conn.execute(
                "UPDATE meetings SET title = ?, title_source = ?, updated_at_ms = ? WHERE id = ?",
                (normalized_title, normalized_source, now_ms, meeting_id),
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.title.updated",
                aggregate_type="meeting",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.title:{int(row['revision']) + 1}:{hashlib.sha256(normalized_title.encode()).hexdigest()[:12]}",
                payload={"title": normalized_title, "title_source": normalized_source},
                correlation_id=meeting_id,
            )
            updated = self._conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        return {**self._meeting_dict(updated), "updated": True}

    def get_meeting(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"meeting not found: {meeting_id}")
        return self._meeting_dict(row)

    def finalize_migration_only_meeting(
        self,
        *,
        meeting_id: str,
        source_checksum: str,
        now_ms: int,
    ) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        source_checksum = _required(source_checksum, "source_checksum")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            meeting = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            if meeting is None:
                return False
            final_events = self._conn.execute(
                "SELECT causation_id FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'transcript.segment.finalized'",
                (meeting_id,),
            ).fetchall()
            if not final_events or any(
                not str(row["causation_id"] or "").startswith("migration:") for row in final_events
            ):
                return False
            self._conn.execute(
                "UPDATE meetings SET state = 'ended', "
                "started_at_ms = CASE WHEN COALESCE(started_at_ms, 0) < 1000000000000 "
                "THEN ? ELSE started_at_ms END, "
                "ended_at_ms = CASE WHEN COALESCE(ended_at_ms, 0) < 1000000000000 "
                "THEN ? ELSE ended_at_ms END, "
                "created_at_ms = CASE WHEN created_at_ms < 1000000000000 "
                "THEN ? ELSE created_at_ms END, "
                "revision = revision + 1, "
                "updated_at_ms = CASE WHEN updated_at_ms < 1000000000000 "
                "THEN ? ELSE MAX(updated_at_ms, ?) END WHERE id = ? AND ("
                "state != 'ended' OR COALESCE(started_at_ms, 0) < 1000000000000 OR "
                "COALESCE(ended_at_ms, 0) < 1000000000000 OR "
                "created_at_ms < 1000000000000 OR updated_at_ms < 1000000000000)",
                (now_ms, now_ms, now_ms, now_ms, now_ms, meeting_id),
            )
            idempotency_key = f"meeting.migration.completed:{source_checksum}"
            existing = self._conn.execute(
                "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                (meeting_id, idempotency_key),
            ).fetchone()
            if existing is None:
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="meeting.migration.completed",
                    aggregate_type="meeting",
                    aggregate_id=meeting_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=idempotency_key,
                    payload={"meeting_id": meeting_id, "state": "ended"},
                    correlation_id=f"migration:{source_checksum}",
                )
        return True

    def reconcile_migrated_transcript_correction(
        self,
        *,
        meeting_id: str,
        final_id: str,
        segment_id: str,
        migration_name: str,
        source_checksum: str,
        original_text: str,
        normalized_text: str,
        correction_status: str,
        now_ms: int,
    ) -> bool:
        """Restore canonical revision state for one migration-owned segment.

        Shadow migration intentionally creates no correction jobs because the
        legacy canonical projection has already applied its revisions. Older
        migrations left those rows permanently ``pending`` and discarded the
        pre-revision text. Reconcile only rows proven to belong to this exact
        migration and never overwrite a segment that has a real correction
        job or has drifted from the source canonical text.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        final_id = _required(final_id, "final_id")
        segment_id = _required(segment_id, "segment_id")
        migration_name = _required(migration_name, "migration_name")
        source_checksum = _required(source_checksum, "source_checksum")
        original_text = _required(original_text, "original_text")
        normalized_text = _required(normalized_text, "normalized_text")
        normalized_status = str(correction_status or "").strip().lower()
        if normalized_status not in {"changed", "no_change"}:
            raise ValueError("migration correction status must be changed or no_change")
        updated_at_ms = max(0, int(now_ms))
        with self._write_transaction():
            if not self._can_restore_migrated_correction_locked(
                meeting_id, final_id, segment_id, migration_name, source_checksum, normalized_text,
            ):
                return False
            result = self._restore_migrated_transcript_locked(
                original_text, normalized_text, normalized_status, updated_at_ms, meeting_id, segment_id,
                final_id,
            )
        return result.rowcount == 1

    def _can_restore_migrated_correction_locked(
        self, meeting_id, final_id, segment_id, migration_name, source_checksum, normalized_text,
    ):
        event = self._conn.execute(
            "SELECT causation_id FROM meeting_events WHERE meeting_id = ? "
            "AND type = 'transcript.segment.finalized' AND idempotency_key = ?",
            (meeting_id, f"transcript.final:{final_id}"),
        ).fetchone()
        segment = self._conn.execute(
            "SELECT normalized_text FROM transcript_segments WHERE meeting_id = ? "
            "AND segment_id = ? AND final_id = ?",
            (meeting_id, segment_id, final_id),
        ).fetchone()
        causation_id = str(event["causation_id"] or "") if event is not None else ""
        event_checksum = causation_id.removeprefix("migration:")
        current_marker = self._conn.execute(
            "SELECT 1 FROM v2_migration_markers WHERE migration_name = ? "
            "AND source_checksum = ? LIMIT 1",
            (migration_name, source_checksum),
        ).fetchone()
        event_marker = self._conn.execute(
            "SELECT 1 FROM v2_migration_markers WHERE migration_name = ? "
            "AND source_checksum = ? LIMIT 1",
            (migration_name, event_checksum),
        ).fetchone()
        has_non_migration_final = self._conn.execute(
            "SELECT 1 FROM meeting_events WHERE meeting_id = ? "
            "AND type = 'transcript.segment.finalized' "
            "AND (causation_id IS NULL OR causation_id NOT LIKE 'migration:%') "
            "LIMIT 1",
            (meeting_id,),
        ).fetchone()
        if (
            event is None
            or not causation_id.startswith("migration:")
            or current_marker is None
            or event_marker is None
            or has_non_migration_final is not None
            or segment is None
            or str(segment["normalized_text"] or "") != normalized_text
        ):
            return False
        has_real_correction_job = self._conn.execute(
            "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
            "AND evidence_segment_id = ? LIMIT 1",
            (meeting_id, segment_id),
        ).fetchone()
        if has_real_correction_job is not None:
            return False
        return True

    def _restore_migrated_transcript_locked(
        self, original_text, normalized_text, normalized_status, updated_at_ms, meeting_id, segment_id,
        final_id,
    ):
        result = self._conn.execute(
            "UPDATE transcript_segments SET text = ?, normalized_text = ?, "
            "revision = CASE WHEN ? = 'changed' THEN MAX(revision, 2) ELSE revision END, "
            "correction_status = ?, correction_before_text = ?, correction_after_text = ?, "
            "correction_error_class = NULL, correction_updated_at_ms = ?, "
            "updated_at_ms = MAX(updated_at_ms, ?) "
            "WHERE meeting_id = ? AND segment_id = ? AND final_id = ?",
            (
                original_text,
                normalized_text,
                normalized_status,
                normalized_status,
                original_text,
                normalized_text,
                updated_at_ms,
                updated_at_ms,
                meeting_id,
                segment_id,
                final_id,
            ),
        )
        return result
