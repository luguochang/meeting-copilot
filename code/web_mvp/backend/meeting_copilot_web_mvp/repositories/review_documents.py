from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..transcript_recovery_persistence import order_transcript_for_reading
from .errors import ReviewDocumentConflict
from .projection_utils import _review_content_json, _stable_id
from .review_source import authored_transcript, review_source, user_final_content
from .validation import _required, _validated_document_kind


class ReviewDocumentsMixin:

    def _canonical_transcript_state_locked(self, meeting_id: str) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT segment_id, transcript_seq, revision, normalized_text, started_at_ms, recovery_job_id, evidence_hash FROM transcript_segments "
            "WHERE meeting_id = ? AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq",
            (meeting_id,),
        ).fetchall()
        material = [
            {
                "segment_id": row["segment_id"],
                "transcript_seq": int(row["transcript_seq"]),
                "revision": int(row["revision"]),
                "text": row["normalized_text"],
            }
            for row in order_transcript_for_reading([dict(row) for row in rows])
        ]
        return review_source(self._conn, meeting_id, material, rows[-1] if rows else None)

    def has_authored_transcript(self, meeting_id: str) -> bool:
        with self._lock:
            return authored_transcript(self._conn, meeting_id) is not None

    def capture_completed_source(self, meeting_id: str) -> dict[str, Any] | None:
        """Legacy endpoints can also target a completed V2 meeting."""
        with self._lock:
            ended = self._conn.execute(
                "SELECT 1 FROM meetings WHERE id=? AND state='ended'", (meeting_id,),
            ).fetchone()
            if ended is None:
                return None
            source = self._canonical_transcript_state_locked(meeting_id)
            return source if source["authored"] or source["latest"] is not None else None

    def capture_generation_source(self, job: dict[str, Any]) -> dict[str, Any]:
        # Bind the input and revision together, after optional correction has
        # settled. The claim can have been queued before the final was edited.
        with self._write_transaction():
            source = self._canonical_transcript_state_locked(job["meeting_id"])
            self._review_publication_time_locked(
                meeting_id=job["meeting_id"], job_id=job["id"], kind=job.get("kind"),
                claim=job, now_ms=0, expected_transcript_hash=source["hash"],
                expected_transcript_revision=source["revision"],
            )
            self._conn.execute(
                "UPDATE jobs SET evidence_hash=?, input_version=? WHERE id=? AND kind IN ('minutes','approach')",
                (source["hash"], source["revision"], job["id"]),
            )
            return source

    def capture_review_source(self, meeting_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._canonical_transcript_state_locked(_required(meeting_id, "meeting_id"))
            return {"revision": state["revision"], "hash": state["hash"]}

    def canonical_review_segment_ids(self, meeting_id: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT segment_id FROM transcript_segments WHERE meeting_id=? AND duplicate_of_segment_id IS NULL",
                (_required(meeting_id, "meeting_id"),),
            )
            return {row["segment_id"] for row in rows}

    def _invalidate_review_sources_locked(
        self, *, meeting_id: str, now_ms: int, source_id: str, keep_transcript: bool = False,
    ) -> None:
        rows = self._conn.execute(
            "SELECT document_id, document_kind, revision FROM review_documents "
            "WHERE meeting_id = ? AND dirty_state = 'saved' AND (? = 0 OR document_kind != 'transcript')",
            (meeting_id, keep_transcript),
        ).fetchall()
        self._conn.execute(
            "UPDATE review_documents SET dirty_state = 'stale', revision = revision + 1, updated_at_ms = ? "
            "WHERE meeting_id = ? AND dirty_state = 'saved' AND (? = 0 OR document_kind != 'transcript')",
            (now_ms, meeting_id, keep_transcript),
        )
        # An old search projection must stop answering queries immediately.
        # Rebuilding is local work requested through the existing index job.
        self._conn.execute("DELETE FROM search_documents WHERE meeting_id = ?", (meeting_id,))
        for row in rows:
            from ..source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "review_document", row["document_id"], now_ms)
            self._append_event_locked(
                meeting_id=meeting_id, event_type="review_document.source.changed",
                aggregate_type="review_document", aggregate_id=row["document_id"],
                occurred_at_ms=now_ms,
                idempotency_key=f"review_document.source:{row['document_id']}:{source_id}",
                payload={"document_kind": row["document_kind"], "revision": int(row["revision"]) + 1, "dirty_state": "stale"},
                correlation_id=meeting_id, causation_id=source_id,
            )

    def _review_document_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        with self._lock:
            origins = self._conn.execute(
                "SELECT version_kind, source_transcript_revision FROM review_document_revisions "
                "WHERE document_id = ? AND ((version_kind = 'ai_generated' AND version = ?) "
                "OR (version_kind = 'user_final' AND version = ?))",
                (row["document_id"], row["ai_version"], row["user_version"]),
            ).fetchall()
        source_revisions = {item["version_kind"]: int(item["source_transcript_revision"]) for item in origins}
        return {
            "document_id": row["document_id"],
            "meeting_id": row["meeting_id"],
            "document_kind": row["document_kind"],
            "source_transcript_revision": int(row["source_transcript_revision"]),
            "revision": int(row["revision"]),
            "ai_generated": {
                "version": int(row["ai_version"]),
                "source_transcript_revision": source_revisions.get("ai_generated", int(row["source_transcript_revision"])),
                "content": json.loads(row["ai_content_json"]) if row["ai_content_json"] is not None else None,
            },
            "user_final": {
                "version": int(row["user_version"]),
                "source_transcript_revision": source_revisions.get("user_final", int(row["source_transcript_revision"])),
                "content": user_final_content(row),
                "modified": bool(row["user_modified"]),
            },
            "dirty_state": row["dirty_state"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def get_review_document(self, meeting_id: str, document_kind: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        document_kind = _validated_document_kind(document_kind)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM review_documents WHERE meeting_id = ? AND document_kind = ?",
                (meeting_id, document_kind),
            ).fetchone()
        if row is None:
            if not self.meeting_exists(meeting_id):
                raise KeyError(f"meeting not found: {meeting_id}")
            raise KeyError(f"review document not found: {meeting_id}/{document_kind}")
        return self._review_document_dict(row)

    def list_review_documents(self, meeting_id: str) -> dict[str, dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT * FROM review_documents WHERE meeting_id = ? "
                "AND document_kind IN ('minutes', 'decisions', 'action_items', 'risks', 'transcript') "
                "ORDER BY document_kind",
                (meeting_id,),
            ).fetchall()
        return {str(row["document_kind"]): self._review_document_dict(row) for row in rows}

    def list_review_document_revisions(
        self,
        meeting_id: str,
        document_kind: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        document = self.get_review_document(meeting_id, document_kind)
        limit = int(limit)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM review_document_revisions WHERE document_id = ? ORDER BY revision DESC LIMIT ?",
                (document["document_id"], limit),
            ).fetchall()
        return [
            {
                "document_id": row["document_id"],
                "revision": int(row["revision"]),
                "version_kind": row["version_kind"],
                "version": int(row["version"]),
                "author": row["author"],
                "source_transcript_revision": int(row["source_transcript_revision"]),
                "content": json.loads(row["content_json"]),
                "created_at_ms": int(row["created_at_ms"]),
            }
            for row in rows
        ]

    def save_user_final_document(
        self,
        *,
        meeting_id: str,
        document_kind: str,
        expected_revision: int,
        content: Any,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        document_kind = _validated_document_kind(document_kind)
        expected_revision = int(expected_revision)
        if expected_revision < 0:
            raise ValueError("expected_revision must be non-negative")
        content_json = _review_content_json(content)
        now_ms = max(0, int(now_ms))
        document_id = _stable_id("review_document", meeting_id, document_kind)
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            row = self._conn.execute(
                "SELECT * FROM review_documents WHERE meeting_id = ? AND document_kind = ?",
                (meeting_id, document_kind),
            ).fetchone()
            current_revision = int(row["revision"]) if row is not None else 0
            if expected_revision != current_revision:
                raise ReviewDocumentConflict(
                    expected_revision=expected_revision,
                    current_document=self._review_document_dict(row) if row is not None else None,
                )
            revision, user_version = self._write_user_document_revision_locked(
                meeting_id, current_revision, row, now_ms, document_id, document_kind, content_json,
            )
            if document_kind == "transcript":
                self._invalidate_review_sources_locked(
                    meeting_id=meeting_id, source_id=f"manual:{revision}", now_ms=now_ms, keep_transcript=True,
                )
            stored = self._conn.execute(
                "SELECT * FROM review_documents WHERE document_id = ?", (document_id,)
            ).fetchone()
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="review_document.user_final.saved",
                aggregate_type="review_document",
                aggregate_id=document_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"review_document.user_final:{document_id}:{revision}",
                payload={"document_kind": document_kind, "revision": revision, "user_version": user_version},
                correlation_id=meeting_id,
            )
            from ..source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "review_document", document_id, now_ms)
        return self._review_document_dict(stored)

    def _write_user_document_revision_locked(
        self, meeting_id, current_revision, row, now_ms, document_id, document_kind, content_json,
    ):
        source_revision = int(self._canonical_transcript_state_locked(meeting_id)["revision"])
        revision = current_revision + 1
        user_version = int(row["user_version"]) + 1 if row is not None else 1
        created_at_ms = int(row["created_at_ms"]) if row is not None else now_ms
        self._conn.execute(
            "INSERT INTO review_documents (document_id, meeting_id, document_kind, "
            "source_transcript_revision, revision, ai_version, user_version, ai_content_json, "
            "user_content_json, user_modified, dirty_state, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?, 1, 'saved', ?, ?) "
            "ON CONFLICT(meeting_id, document_kind) DO UPDATE SET "
            "source_transcript_revision = excluded.source_transcript_revision, "
            "revision = excluded.revision, user_version = excluded.user_version, "
            "user_content_json = excluded.user_content_json, user_modified = 1, "
            "dirty_state = 'saved', updated_at_ms = excluded.updated_at_ms",
            (
                document_id,
                meeting_id,
                document_kind,
                source_revision,
                revision,
                user_version,
                content_json,
                created_at_ms,
                now_ms,
            ),
        )
        self._conn.execute(
            "INSERT INTO review_document_revisions (document_id, revision, version_kind, version, "
            "author, source_transcript_revision, content_json, created_at_ms) "
            "VALUES (?, ?, 'user_final', ?, 'user', ?, ?, ?)",
            (document_id, revision, user_version, source_revision, content_json, now_ms),
        )
        return revision, user_version

    def _save_ai_generated_document_locked(
        self,
        *,
        meeting_id: str,
        document_kind: str,
        content: Any,
        author: str,
        now_ms: int,
    ) -> dict[str, Any]:
        content_json = _review_content_json(content)
        document_id = _stable_id("review_document", meeting_id, document_kind)
        row = self._conn.execute(
            "SELECT * FROM review_documents WHERE meeting_id = ? AND document_kind = ?",
            (meeting_id, document_kind),
        ).fetchone()
        if row is not None:
            replay = self._conn.execute(
                "SELECT 1 FROM review_document_revisions WHERE document_id = ? "
                "AND version_kind = 'ai_generated' AND author = ?",
                (document_id, author),
            ).fetchone()
            if replay is not None:
                return self._review_document_dict(row)
        return self._write_generated_document_revision_locked(
            meeting_id, row, now_ms, document_id, document_kind, content_json, author,
        )

    def _write_generated_document_revision_locked(
        self, meeting_id, row, now_ms, document_id, document_kind, content_json, author,
    ):
        source_revision = int(self._canonical_transcript_state_locked(meeting_id)["revision"])
        created_at_ms = int(row["created_at_ms"]) if row is not None else now_ms
        current_revision = int(row["revision"]) if row is not None else 0
        ai_version = int(row["ai_version"]) + 1 if row is not None else 1
        initialize_user = row is None or row["user_content_json"] is None
        user_version = (int(row["user_version"]) if row is not None else 0) + int(initialize_user)
        ai_revision = current_revision + 1
        final_revision = ai_revision + int(initialize_user)
        self._conn.execute(
            "INSERT INTO review_documents (document_id, meeting_id, document_kind, "
            "source_transcript_revision, revision, ai_version, user_version, ai_content_json, "
            "user_content_json, user_modified, dirty_state, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'saved', ?, ?) "
            "ON CONFLICT(meeting_id, document_kind) DO UPDATE SET "
            "source_transcript_revision = CASE WHEN review_documents.user_modified = 1 "
            "THEN review_documents.source_transcript_revision ELSE excluded.source_transcript_revision END, "
            "revision = excluded.revision, ai_version = excluded.ai_version, "
            "user_version = excluded.user_version, ai_content_json = excluded.ai_content_json, "
            "user_content_json = COALESCE(review_documents.user_content_json, excluded.user_content_json), "
            "dirty_state = CASE WHEN review_documents.user_modified = 1 THEN review_documents.dirty_state ELSE 'saved' END, "
            "updated_at_ms = excluded.updated_at_ms",
            (
                document_id,
                meeting_id,
                document_kind,
                source_revision,
                final_revision,
                ai_version,
                user_version,
                content_json,
                content_json if initialize_user else row["user_content_json"],
                created_at_ms,
                now_ms,
            ),
        )
        self._conn.execute(
            "INSERT INTO review_document_revisions (document_id, revision, version_kind, version, "
            "author, source_transcript_revision, content_json, created_at_ms) "
            "VALUES (?, ?, 'ai_generated', ?, ?, ?, ?, ?)",
            (document_id, ai_revision, ai_version, author, source_revision, content_json, now_ms),
        )
        if initialize_user:
            self._conn.execute(
                "INSERT INTO review_document_revisions (document_id, revision, version_kind, version, "
                "author, source_transcript_revision, content_json, created_at_ms) "
                "VALUES (?, ?, 'user_final', ?, 'system:initial_ai_copy', ?, ?, ?)",
                (document_id, final_revision, user_version, source_revision, content_json, now_ms),
            )
        stored = self._conn.execute("SELECT * FROM review_documents WHERE document_id = ?", (document_id,)).fetchone()
        return self._review_document_dict(stored)

    def save_ai_generated_document(
        self,
        *,
        meeting_id: str,
        document_kind: str,
        content: Any,
        author: str,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        document_kind = _validated_document_kind(document_kind)
        author = _required(author, "author")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            return self._save_ai_generated_document_locked(
                meeting_id=meeting_id,
                document_kind=document_kind,
                content=content,
                author=author,
                now_ms=now_ms,
            )
