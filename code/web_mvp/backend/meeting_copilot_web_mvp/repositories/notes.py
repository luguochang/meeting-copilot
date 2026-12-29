from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from .constants import MAX_NOTE_BODY_BYTES, MAX_NOTE_EVIDENCE_ITEMS, MAX_NOTE_TITLE_CHARACTERS
from .note_creation import is_standalone_note
from .validation import _positive_int_or_error, _required


class NotesMixin:

    def get_note(self, note_id: str) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        with self._lock:
            row = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            if row is None:
                raise KeyError(f"note not found: {note_id}")
            evidence_rows = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
        return self._note_dict(row, evidence_rows=evidence_rows)

    def list_notes(
        self,
        *,
        meeting_id: str | None = None,
        status: str = "active",
        query: str = "",
        before_updated_at_ms: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        normalized_meeting_id = str(meeting_id or "").strip() or None
        normalized_status = str(status or "active").strip()
        if normalized_status not in {"active", "archived", "deleted", "all"}:
            raise ValueError("unsupported note status")
        normalized_query = " ".join(str(query or "").split()).casefold()
        limit = int(limit)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        clauses: list[str] = []
        parameters: list[Any] = []
        if normalized_meeting_id:
            clauses.append("meeting_id = ?")
            parameters.append(normalized_meeting_id)
        if normalized_status != "all":
            clauses.append("status = ?")
            parameters.append(normalized_status)
        if normalized_query:
            clauses.append("(LOWER(title) LIKE ? OR LOWER(body) LIKE ?)")
            like = f"%{normalized_query}%"
            parameters.extend((like, like))
        if before_updated_at_ms is not None:
            clauses.append("updated_at_ms < ?")
            parameters.append(max(0, int(before_updated_at_ms)))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM meeting_notes" + where + " ORDER BY updated_at_ms DESC, note_id LIMIT ?",
                (*parameters, limit),
            ).fetchall()
            note_ids = [str(row["note_id"]) for row in rows]
            evidence_rows = self._conn.execute(
                f"SELECT * FROM meeting_note_evidence WHERE note_id IN ({','.join('?' for _ in note_ids)}) "
                "ORDER BY note_id, ordinal",
                note_ids,
            ).fetchall() if note_ids else []
        evidence_by_note: dict[str, list[sqlite3.Row]] = {}
        for evidence_row in evidence_rows:
            evidence_by_note.setdefault(str(evidence_row["note_id"]), []).append(evidence_row)
        return {
            "notes": [
                self._note_dict(row, evidence_rows=evidence_by_note.get(str(row["note_id"]), []))
                for row in rows
            ],
            "limit": limit,
        }

    def list_notes_page(
        self, *, meeting_id: str | None = None, status: str = "active", query: str = "",
        limit: int = 100, cursor: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """A timestamp plus ID cursor keeps notes sharing a timestamp on distinct pages."""
        if status not in {"active", "archived", "deleted", "all"}:
            raise ValueError("unsupported note status")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id:
            clauses.append("meeting_id=?")
            parameters.append(meeting_id)
        if status != "all":
            clauses.append("status=?")
            parameters.append(status)
        if query.strip():
            clauses.append("(instr(lower(title),lower(?))>0 OR instr(lower(body),lower(?))>0)")
            parameters.extend((query.strip()[:200], query.strip()[:200]))
        if cursor is not None:
            if (not isinstance(cursor, Mapping) or set(cursor) != {"id", "updated_at_ms"}
                    or not isinstance(cursor["id"], str) or not 1 <= len(cursor["id"]) <= 200
                    or any(ord(character) < 32 for character in cursor["id"])
                    or isinstance(cursor["updated_at_ms"], bool) or not isinstance(cursor["updated_at_ms"], int)
                    or not 0 <= cursor["updated_at_ms"] < 2**63):
                raise ValueError("invalid note cursor")
            clauses.append("(updated_at_ms<? OR (updated_at_ms=? AND note_id<?))")
            parameters.extend((cursor["updated_at_ms"], cursor["updated_at_ms"], cursor["id"]))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock:
            fetched = self._conn.execute("SELECT * FROM meeting_notes" + where
                                         + " ORDER BY updated_at_ms DESC,note_id DESC LIMIT ?", (*parameters, limit + 1)).fetchall()
            rows = fetched[:limit]
            note_ids = [row["note_id"] for row in rows]
            evidence = self._conn.execute("SELECT * FROM meeting_note_evidence WHERE note_id IN ("
                                         + ",".join("?" for _ in note_ids) + ") ORDER BY note_id,ordinal", note_ids).fetchall() if note_ids else []
            evidence_by_note: dict[str, list[sqlite3.Row]] = {}
            for row in evidence:
                evidence_by_note.setdefault(row["note_id"], []).append(row)
            items = [self._note_dict(row, evidence_rows=evidence_by_note.get(row["note_id"], [])) for row in rows]
        more = len(fetched) > limit
        return {"items": items, "has_more": more,
                "next_cursor": {"id": rows[-1]["note_id"], "updated_at_ms": rows[-1]["updated_at_ms"]} if more else None}

    def update_note(
        self,
        note_id: str,
        *,
        expected_version: int,
        title: Any = None,
        body: Any = None,
        status: Any = None,
        now_ms: int,
    ) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        expected_version = _positive_int_or_error(expected_version, "expected_version")
        with self._write_transaction():
            row = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            if row is None:
                raise KeyError(f"note not found: {note_id}")
            if int(row["version"]) != expected_version:
                raise ValueError("note version conflict")
            next_title = str(row["title"]) if title is None else " ".join(str(title).split()).strip()
            next_body = str(row["body"]) if body is None else str(body).strip()
            next_status = str(row["status"]) if status is None else str(status).strip()
            if not next_title or len(next_title) > MAX_NOTE_TITLE_CHARACTERS:
                raise ValueError("note title is invalid")
            if (not next_body and not is_standalone_note(note_id)) or len(next_body.encode("utf-8")) > MAX_NOTE_BODY_BYTES:
                raise ValueError("note body is invalid")
            if next_status not in {"active", "archived", "deleted"}:
                raise ValueError("unsupported note status")
            self._conn.execute(
                "UPDATE meeting_notes SET title = ?, body = ?, status = ?, version = version + 1, "
                "updated_at_ms = ? WHERE note_id = ?",
                (next_title, next_body, next_status, max(0, int(now_ms)), note_id),
            )
            from ..source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "note", note_id, max(0, int(now_ms)))
            updated = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            evidence_rows = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
        return self._note_dict(updated, evidence_rows=evidence_rows)

    def add_note_evidence(self, note_id: str, evidence: Any, *, now_ms: int) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        with self._write_transaction():
            note = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            if note is None:
                raise KeyError(f"note not found: {note_id}")
            normalized = self._normalize_note_evidence(evidence, default_meeting_id=note["meeting_id"])
            existing_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM meeting_note_evidence WHERE note_id = ?",
                    (note_id,),
                ).fetchone()[0]
            )
            if existing_count + len(normalized) > MAX_NOTE_EVIDENCE_ITEMS:
                raise ValueError(f"a note may contain at most {MAX_NOTE_EVIDENCE_ITEMS} evidence items")
            ordinal = int(
                self._conn.execute(
                    "SELECT COALESCE(MAX(ordinal), -1) + 1 FROM meeting_note_evidence WHERE note_id = ?",
                    (note_id,),
                ).fetchone()[0]
            )
            for item in normalized:
                self._conn.execute(
                    "INSERT INTO meeting_note_evidence ("
                    "note_id, ordinal, source_meeting_id, segment_id, transcript_seq, start_ms, end_ms, quote"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        note_id,
                        ordinal,
                        item["source_meeting_id"],
                        item["segment_id"],
                        item["transcript_seq"],
                        item["start_ms"],
                        item["end_ms"],
                        item["quote"],
                    ),
                )
                ordinal += 1
            self._conn.execute(
                "UPDATE meeting_notes SET version = version + 1, updated_at_ms = ? WHERE note_id = ?",
                (max(0, int(now_ms)), note_id),
            )
            from ..source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "note", note_id, max(0, int(now_ms)))
        return self.get_note(note_id)

    def delete_note_evidence(self, note_id: str, ordinal: int, *, now_ms: int) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        ordinal = int(ordinal)
        with self._write_transaction():
            result = self._conn.execute(
                "DELETE FROM meeting_note_evidence WHERE note_id = ? AND ordinal = ?",
                (note_id, ordinal),
            )
            if result.rowcount != 1:
                raise KeyError(f"note evidence not found: {note_id}/{ordinal}")
            remaining = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
            for next_ordinal, row in enumerate(remaining):
                if int(row["ordinal"]) != next_ordinal:
                    self._conn.execute(
                        "UPDATE meeting_note_evidence SET ordinal = ? WHERE note_id = ? AND ordinal = ?",
                        (next_ordinal, note_id, int(row["ordinal"])),
                    )
            self._conn.execute(
                "UPDATE meeting_notes SET version = version + 1, updated_at_ms = ? WHERE note_id = ?",
                (max(0, int(now_ms)), note_id),
            )
            from ..source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "note", note_id, max(0, int(now_ms)))
        return self.get_note(note_id)
