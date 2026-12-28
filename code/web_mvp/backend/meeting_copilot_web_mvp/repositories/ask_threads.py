from __future__ import annotations

import json
from typing import Any, Mapping

from ..knowledge_context import source_evidence_state
from .validation import _required


class AskThreadsMixin:

    def create_ask_turn(
        self,
        *,
        meeting_id: str,
        thread_id: str,
        user_message_id: str,
        assistant_message_id: str,
        question: str,
        scope: str,
        evidence: list[dict[str, Any]],
        now_ms: int,
        input_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        thread_id = _required(thread_id, "thread_id")
        user_message_id = _required(user_message_id, "user_message_id")
        assistant_message_id = _required(assistant_message_id, "assistant_message_id")
        question = _required(question, "question")
        if len(question) > 4_000:
            raise ValueError("question must not exceed 4000 characters")
        scope = _required(scope, "scope")
        if scope not in {"selection", "recent", "chapter", "meeting", "project"}:
            raise ValueError("unsupported Ask AI scope")
        evidence_json = json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))
        if len(evidence_json.encode("utf-8")) > 256 * 1024:
            raise ValueError("Ask AI evidence is too large")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._ensure_ask_thread_locked(meeting_id, thread_id, question, now_ms)
            self._conn.execute(
                "INSERT INTO ask_messages (message_id, thread_id, meeting_id, role, content, scope, "
                "evidence_json, status, created_at_ms, updated_at_ms) VALUES (?, ?, ?, 'user', ?, ?, ?, "
                "'completed', ?, ?)",
                (user_message_id, thread_id, meeting_id, question, scope, evidence_json, now_ms, now_ms),
            )
            self._conn.execute(
                "INSERT INTO ask_messages (message_id, thread_id, meeting_id, role, content, scope, "
                "evidence_json, status, created_at_ms, updated_at_ms) VALUES (?, ?, ?, 'assistant', '', ?, ?, "
                "'pending', ?, ?)",
                (assistant_message_id, thread_id, meeting_id, scope, evidence_json, now_ms + 1, now_ms + 1),
            )
            rows = self._conn.execute(
                "SELECT * FROM ask_messages WHERE message_id IN (?, ?) ORDER BY created_at_ms, role DESC",
                (user_message_id, assistant_message_id),
            ).fetchall()
            if input_context:
                self._conn.execute("UPDATE ask_messages SET input_context_json=? WHERE message_id IN (?,?)",
                                   (json.dumps(dict(input_context), ensure_ascii=False), user_message_id, assistant_message_id))
                rows = self._conn.execute("SELECT * FROM ask_messages WHERE message_id IN (?,?) ORDER BY created_at_ms,role DESC",
                                          (user_message_id, assistant_message_id)).fetchall()
        return {"thread_id": thread_id, "messages": [self._ask_message_dict(row) for row in rows]}

    def _ensure_ask_thread_locked(self, meeting_id, thread_id, question, now_ms):
        if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
            raise KeyError(f"meeting not found: {meeting_id}")
        existing_thread = self._conn.execute(
            "SELECT meeting_id FROM ask_threads WHERE thread_id = ?",
            (thread_id,),
        ).fetchone()
        if existing_thread is not None and str(existing_thread["meeting_id"]) != meeting_id:
            raise ValueError("Ask AI thread belongs to a different meeting")
        self._conn.execute(
            "INSERT INTO ask_threads (thread_id, meeting_id, title, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(thread_id) DO UPDATE SET updated_at_ms = excluded.updated_at_ms",
            (thread_id, meeting_id, question[:80], now_ms, now_ms),
        )

    def finish_ask_message(
        self,
        *,
        meeting_id: str,
        message_id: str,
        content: str,
        now_ms: int,
        error_class: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        message_id = _required(message_id, "message_id")
        normalized_content = str(content or "").strip()
        status = "failed" if error_class else "completed"
        if status == "completed" and not normalized_content:
            raise ValueError("assistant response must not be empty")
        with self._write_transaction():
            if error_class is None:
                source_row = self._conn.execute(
                    "SELECT evidence_json,input_context_json FROM ask_messages WHERE meeting_id=? AND message_id=? AND role='assistant' AND status='pending'",
                    (meeting_id, message_id),
                ).fetchone()
                if source_row is not None and source_evidence_state(self._conn, meeting_id, json.loads(source_row["evidence_json"] or "[]")) == "stale":
                    status, error_class = "failed", "EvidenceSuperseded"
                if source_row is not None:
                    from ..user_memory import input_context_state
                    if input_context_state(self._conn, meeting_id, json.loads(source_row["input_context_json"] or "{}")) == "stale":
                        status, error_class = "failed", "InputContextSuperseded"
            result = self._conn.execute(
                "UPDATE ask_messages SET content = ?, status = ?, error_class = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND message_id = ? AND role = 'assistant' AND status = 'pending'",
                (normalized_content, status, str(error_class or "") or None, max(0, int(now_ms)), meeting_id, message_id),
            )
            if result.rowcount != 1:
                raise KeyError(f"pending Ask AI message not found: {message_id}")
            row = self._conn.execute("SELECT * FROM ask_messages WHERE message_id = ?", (message_id,)).fetchone()
            self._conn.execute(
                "UPDATE ask_threads SET updated_at_ms = ? WHERE thread_id = ?",
                (max(0, int(now_ms)), row["thread_id"]),
            )
        return self._ask_message_dict(row)

    def list_ask_threads(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            thread_rows = self._conn.execute(
                "SELECT * FROM ask_threads WHERE meeting_id = ? ORDER BY updated_at_ms, thread_id",
                (meeting_id,),
            ).fetchall()
            message_rows = self._conn.execute(
                "SELECT * FROM ask_messages WHERE meeting_id = ? ORDER BY created_at_ms, message_id",
                (meeting_id,),
            ).fetchall()
        by_thread: dict[str, list[dict[str, Any]]] = {}
        for row in message_rows:
            by_thread.setdefault(str(row["thread_id"]), []).append(self._ask_message_dict(row))
        return {
            "meeting_id": meeting_id,
            "threads": [
                {
                    "thread_id": row["thread_id"],
                    "title": row["title"],
                    "created_at_ms": int(row["created_at_ms"]),
                    "updated_at_ms": int(row["updated_at_ms"]),
                    "messages": by_thread.get(str(row["thread_id"]), []),
                }
                for row in thread_rows
            ],
        }

    def pin_ask_message(self, meeting_id: str, message_id: str, pinned_kind: str | None, *, now_ms: int) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        message_id = _required(message_id, "message_id")
        normalized_kind = str(pinned_kind or "").strip() or None
        if normalized_kind not in {None, "note", "fact", "action_item"}:
            raise ValueError("unsupported pinned_kind")
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE ask_messages SET pinned_kind = ?, updated_at_ms = ? WHERE meeting_id = ? "
                "AND message_id = ? AND role = 'assistant' AND status = 'completed'",
                (normalized_kind, max(0, int(now_ms)), meeting_id, message_id),
            )
            if result.rowcount != 1:
                raise KeyError(f"completed Ask AI message not found: {message_id}")
            row = self._conn.execute("SELECT * FROM ask_messages WHERE message_id = ?", (message_id,)).fetchone()
        return self._ask_message_dict(row)
