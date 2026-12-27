from __future__ import annotations

import re
import sqlite3
from typing import Any

from .constants import DEFAULT_EVENT_PAGE_LIMIT, MAX_EVENT_PAGE_LIMIT
from .projection_utils import _stable_id
from .validation import _required


class EventPagesMixin:

    def list_events(
        self,
        meeting_id: str,
        *,
        after_seq: int = 0,
        limit: int = DEFAULT_EVENT_PAGE_LIMIT,
    ) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        after_seq = max(0, int(after_seq))
        limit = int(limit)
        if not 1 <= limit <= MAX_EVENT_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_EVENT_PAGE_LIMIT}")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM meeting_events WHERE meeting_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (meeting_id, after_seq, limit),
            ).fetchall()
        return [self._event_dict(row) for row in rows]

    def list_event_page(
        self,
        meeting_id: str,
        *,
        after_seq: int = 0,
        limit: int = DEFAULT_EVENT_PAGE_LIMIT,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        after_seq = max(0, int(after_seq))
        limit = int(limit)
        if not 1 <= limit <= MAX_EVENT_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_EVENT_PAGE_LIMIT}")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM meeting_events WHERE meeting_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (meeting_id, after_seq, limit + 1),
            ).fetchall()
        has_more = len(rows) > limit
        visible = rows[:limit]
        events = [self._event_dict(row) for row in visible]
        next_after_seq = int(events[-1]["seq"]) if events else after_seq
        return {
            "meeting_id": meeting_id,
            "after_seq": after_seq,
            "last_seq": next_after_seq,
            "events": events,
            "has_more": has_more,
            "next_after_seq": next_after_seq,
        }

    def list_chapters(self, meeting_id: str, *, query: str = "") -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_query = " ".join(str(query or "").split()).casefold()
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT paragraph.*, GROUP_CONCAT(mapping.checkpoint_id, char(31)) AS checkpoint_ids "
                "FROM semantic_paragraphs paragraph LEFT JOIN semantic_paragraph_checkpoints mapping "
                "ON mapping.meeting_id = paragraph.meeting_id AND mapping.paragraph_id = paragraph.paragraph_id "
                "WHERE paragraph.meeting_id = ? GROUP BY paragraph.meeting_id, paragraph.paragraph_id "
                "ORDER BY paragraph.start_ms, paragraph.paragraph_id",
                (meeting_id,),
            ).fetchall()
        groups: list[list[sqlite3.Row]] = []
        for row in rows:
            current = groups[-1] if groups else None
            current_start = int(current[0]["start_ms"] or 0) if current else 0
            row_start = int(row["start_ms"] or current_start)
            if current is None or len(current) >= 6 or row_start - current_start >= 5 * 60_000:
                groups.append([row])
            else:
                current.append(row)
        chapters: list[dict[str, Any]] = []
        for index, group in enumerate(groups, start=1):
            text = "\n".join(str(row["text"] or "").strip() for row in group if str(row["text"] or "").strip())
            if normalized_query and normalized_query not in text.casefold():
                continue
            checkpoint_ids = [
                checkpoint_id
                for row in group
                for checkpoint_id in str(row["checkpoint_ids"] or "").split(chr(31))
                if checkpoint_id
            ]
            first = group[0]
            title_source = re.split(r"[。！？!?；;\n]", text, maxsplit=1)[0].strip()
            chapters.append(
                {
                    "chapter_id": _stable_id("chapter", meeting_id, str(first["paragraph_id"])),
                    "index": index,
                    "title": title_source[:36] or f"第 {index} 章",
                    "text": text,
                    "start_ms": first["start_ms"],
                    "end_ms": group[-1]["end_ms"],
                    "paragraph_ids": [str(row["paragraph_id"]) for row in group],
                    "evidence_segment_ids": checkpoint_ids,
                }
            )
        return {"meeting_id": meeting_id, "query": query, "chapters": chapters}
