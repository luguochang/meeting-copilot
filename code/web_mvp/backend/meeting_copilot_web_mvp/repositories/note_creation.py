from __future__ import annotations

import json
import re
import uuid
from typing import Any, Mapping

from ..knowledge_context import source_evidence_state
from .constants import (
    MAX_NOTE_BODY_BYTES,
    MAX_NOTE_EVIDENCE_ITEMS,
    MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS,
    MAX_NOTE_TITLE_CHARACTERS,
)
from .projection_utils import _stable_id
from .validation import _positive_int_or_error, _required


# Meeting deletion sets meeting_id to NULL. Reserve a distinct ID namespace so
# independent notes keep their origin without a schema change or synthetic meeting.
_STANDALONE_PREFIX = "note_standalone_"


def is_standalone_note(note_id: str) -> bool:
    return note_id.startswith(_STANDALONE_PREFIX)


class NoteCreationMixin:

    def create_standalone_note(self, *, title: str, body: str, now_ms: int) -> dict[str, Any]:
        return self.create_note(
            note_id=f"{_STANDALONE_PREFIX}{uuid.uuid4().hex}", meeting_id=None,
            title=title.strip() or "未命名笔记", body=body, source_kind="manual",
            source_message_id=None, evidence=[], now_ms=now_ms,
        )

    def _migrate_pinned_ask_notes(self) -> None:
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT * FROM ask_messages WHERE role = 'assistant' AND status = 'completed' "
                "AND pinned_kind = 'note' ORDER BY created_at_ms, message_id"
            ).fetchall()
            for row in rows:
                note_id = _stable_id("note", "ask", str(row["message_id"]))
                body = str(row["content"] or "").strip()
                if not body:
                    continue
                title = re.split(r"[。！？!?\n]", body, maxsplit=1)[0].strip()[:MAX_NOTE_TITLE_CHARACTERS]
                self._conn.execute(
                    "INSERT OR IGNORE INTO meeting_notes ("
                    "note_id, meeting_id, title, body, source_kind, source_message_id, version, status, "
                    "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, 'ask_ai', ?, 1, 'active', ?, ?)",
                    (
                        note_id,
                        row["meeting_id"],
                        title or "AI 会议笔记",
                        body,
                        row["message_id"],
                        int(row["created_at_ms"]),
                        int(row["updated_at_ms"]),
                    ),
                )
                try:
                    evidence = json.loads(row["evidence_json"] or "[]")
                except (TypeError, ValueError, json.JSONDecodeError):
                    evidence = []
                if not isinstance(evidence, list):
                    evidence = []
                for ordinal, item in enumerate(evidence[:MAX_NOTE_EVIDENCE_ITEMS]):
                    if not isinstance(item, Mapping):
                        continue
                    segment_id = str(item.get("segment_id") or "").strip()
                    quote = str(item.get("quote") or "").strip()
                    if not segment_id or not quote:
                        continue
                    self._conn.execute(
                        "INSERT OR IGNORE INTO meeting_note_evidence ("
                        "note_id, ordinal, source_meeting_id, segment_id, transcript_seq, start_ms, end_ms, quote"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            note_id,
                            ordinal,
                            row["meeting_id"],
                            segment_id,
                            item.get("transcript_seq"),
                            item.get("start_ms"),
                            item.get("end_ms"),
                            quote[:MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS],
                        ),
                    )

    @staticmethod
    def _normalize_note_evidence(
        evidence: Any,
        *,
        default_meeting_id: str | None,
    ) -> list[dict[str, Any]]:
        if evidence is None:
            return []
        if not isinstance(evidence, list) or len(evidence) > MAX_NOTE_EVIDENCE_ITEMS:
            raise ValueError(f"evidence must contain at most {MAX_NOTE_EVIDENCE_ITEMS} items")
        normalized: list[dict[str, Any]] = []
        for index, item in enumerate(evidence):
            if not isinstance(item, Mapping):
                raise ValueError(f"evidence[{index}] must be an object")
            segment_id = _required(str(item.get("segment_id") or ""), f"evidence[{index}].segment_id")
            quote = _required(str(item.get("quote") or ""), f"evidence[{index}].quote")
            if len(quote) > MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS:
                raise ValueError(f"evidence[{index}].quote is too long")
            transcript_seq = item.get("transcript_seq")
            if transcript_seq is not None:
                transcript_seq = _positive_int_or_error(transcript_seq, f"evidence[{index}].transcript_seq")
            start_ms = item.get("start_ms")
            end_ms = item.get("end_ms")
            start_ms = None if start_ms is None else max(0, int(start_ms))
            end_ms = None if end_ms is None else max(0, int(end_ms))
            if start_ms is not None and end_ms is not None and end_ms < start_ms:
                raise ValueError(f"evidence[{index}] has an invalid time range")
            source_meeting_id = str(item.get("meeting_id") or default_meeting_id or "").strip() or None
            normalized.append(
                {
                    "source_meeting_id": source_meeting_id,
                    "segment_id": segment_id,
                    "transcript_seq": transcript_seq,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "quote": quote,
                }
            )
        return normalized

    def create_note(
        self,
        *,
        note_id: str,
        meeting_id: str | None,
        title: str,
        body: str,
        source_kind: str,
        source_message_id: str | None,
        evidence: Any,
        now_ms: int,
    ) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        normalized_meeting_id = str(meeting_id or "").strip() or None
        normalized_body = body.strip() if is_standalone_note(note_id) else _required(body, "body")
        if len(normalized_body.encode("utf-8")) > MAX_NOTE_BODY_BYTES:
            raise ValueError("note body is too large")
        normalized_title = " ".join(str(title or "").split()).strip()
        if not normalized_title:
            normalized_title = re.split(r"[。！？!?\n]", normalized_body, maxsplit=1)[0].strip()
        if not normalized_title:
            normalized_title = "未命名笔记"
        if len(normalized_title) > MAX_NOTE_TITLE_CHARACTERS:
            raise ValueError(f"title must not exceed {MAX_NOTE_TITLE_CHARACTERS} characters")
        normalized_source_kind = str(source_kind or "").strip()
        if normalized_source_kind not in {"selection", "ask_ai", "manual"}:
            raise ValueError("unsupported note source_kind")
        normalized_source_message_id = str(source_message_id or "").strip() or None
        normalized_evidence = self._normalize_note_evidence(
            evidence,
            default_meeting_id=normalized_meeting_id,
        )
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if normalized_source_message_id:
                existing = self._conn.execute(
                    "SELECT * FROM meeting_notes WHERE source_message_id = ?",
                    (normalized_source_message_id,),
                ).fetchone()
                if existing is not None:
                    evidence_rows = self._conn.execute(
                        "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                        (existing["note_id"],),
                    ).fetchall()
                    return self._note_dict(existing, evidence_rows=evidence_rows)
            self._validate_note_source_locked(normalized_meeting_id, normalized_source_message_id)
            self._insert_note_with_evidence_locked(
                note_id, normalized_meeting_id, normalized_title, normalized_body, normalized_source_kind,
                normalized_source_message_id, now_ms, normalized_evidence,
            )
            row = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            evidence_rows = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
        return self._note_dict(row, evidence_rows=evidence_rows)

    def _validate_note_source_locked(self, normalized_meeting_id, normalized_source_message_id):
        if normalized_meeting_id and self._conn.execute(
            "SELECT 1 FROM meetings WHERE id = ?", (normalized_meeting_id,)
        ).fetchone() is None:
            raise KeyError(f"meeting not found: {normalized_meeting_id}")
        if normalized_source_message_id:
            message = self._conn.execute(
                "SELECT meeting_id, role, status, evidence_json FROM ask_messages WHERE message_id = ?",
                (normalized_source_message_id,),
            ).fetchone()
            if message is None or message["role"] != "assistant" or message["status"] != "completed":
                raise KeyError(f"completed Ask AI message not found: {normalized_source_message_id}")
            if normalized_meeting_id and str(message["meeting_id"]) != normalized_meeting_id:
                raise ValueError("Ask AI message belongs to a different meeting")
            if source_evidence_state(self._conn, str(message["meeting_id"]), json.loads(message["evidence_json"] or "[]")) == "stale":
                raise ValueError("回答来源已经变化，请重新核对后保存笔记")

    def _insert_note_with_evidence_locked(
        self, note_id, normalized_meeting_id, normalized_title, normalized_body, normalized_source_kind,
        normalized_source_message_id, now_ms, normalized_evidence,
    ):
        self._conn.execute(
            "INSERT INTO meeting_notes ("
            "note_id, meeting_id, title, body, source_kind, source_message_id, version, status, "
            "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, 1, 'active', ?, ?)",
            (
                note_id,
                normalized_meeting_id,
                normalized_title,
                normalized_body,
                normalized_source_kind,
                normalized_source_message_id,
                now_ms,
                now_ms,
            ),
        )
        for ordinal, item in enumerate(normalized_evidence):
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
