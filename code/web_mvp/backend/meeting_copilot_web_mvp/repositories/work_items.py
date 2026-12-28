from __future__ import annotations

from typing import Any

from .constants import AGENT_WORK_ITEM_STATES
from .validation import _required


class WorkItemsMixin:

    def list_agent_work_items(
        self,
        meeting_id: str,
        *,
        state: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        normalized_state = str(state or "").strip() or None
        if normalized_state is not None and normalized_state not in AGENT_WORK_ITEM_STATES:
            raise ValueError("unsupported agent work item state")
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            clauses = ["meeting_id = ?"]
            parameters: list[Any] = [meeting_id]
            if normalized_state is not None:
                clauses.append("state = ?")
                parameters.append(normalized_state)
            if kind is not None:
                if kind not in {"commitment", "discussion"}:
                    raise ValueError("unsupported agent work item kind")
                clauses.append("kind = ?")
                parameters.append(kind)
            parameters.append(limit)
            rows = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE " + " AND ".join(clauses) +
                " ORDER BY CASE state WHEN 'ready' THEN 0 WHEN 'waiting_for_evidence' THEN 1 ELSE 2 END, priority DESC, updated_at_ms DESC LIMIT ?",
                parameters,
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                evidence_rows = self._conn.execute(
                    "SELECT * FROM agent_work_item_evidence WHERE work_item_id = ? ORDER BY observed_at_ms, segment_id, revision",
                    (row["work_item_id"],),
                ).fetchall()
                result.append(self._agent_work_item_dict(row, evidence_rows=evidence_rows))
            return result

    def get_agent_work_item(self, meeting_id: str, work_item_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        work_item_id = _required(work_item_id, "work_item_id")
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? AND work_item_id = ?",
                (meeting_id, work_item_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"agent work item not found: {work_item_id}")
            evidence_rows = self._conn.execute(
                "SELECT * FROM agent_work_item_evidence WHERE work_item_id = ? ORDER BY observed_at_ms, segment_id, revision",
                (work_item_id,),
            ).fetchall()
            return self._agent_work_item_dict(row, evidence_rows=evidence_rows)

    def update_agent_work_item_state(
        self,
        *,
        meeting_id: str,
        work_item_id: str,
        state: str,
        now_ms: int,
        expected_version: int | None = None,
        failure_reason: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        work_item_id = _required(work_item_id, "work_item_id")
        state = _required(state, "state")
        if state not in AGENT_WORK_ITEM_STATES:
            raise ValueError("unsupported agent work item state")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? AND work_item_id = ?",
                (meeting_id, work_item_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"agent work item not found: {work_item_id}")
            if row["kind"] == "discussion":
                raise ValueError("discussion state must use the versioned discussion update")
            if expected_version is not None and int(row["version"]) != int(expected_version):
                raise RuntimeError("agent work item version conflict")
            resolved_at_ms = now_ms if state == "resolved" else None
            self._conn.execute(
                "UPDATE agent_work_items SET state = ?, version = version + 1, failure_reason = ?, "
                "resolved_at_ms = ?, updated_at_ms = ? WHERE meeting_id = ? AND work_item_id = ?",
                (state, failure_reason, resolved_at_ms, now_ms, meeting_id, work_item_id),
            )
        return self.get_agent_work_item(meeting_id, work_item_id)
