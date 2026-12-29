"""Transient job ownership and terminal copilot history share the meeting deletion boundary."""

from __future__ import annotations

import json
import time
from typing import Any

from ..knowledge_context import source_evidence_state


EVENT_TYPE = "copilot_v2.status"


class CopilotEvents:
    def __init__(self, persistence):
        self.db = persistence
        if persistence is not None:
            with persistence._lock:
                if not hasattr(persistence, "_copilot_claims"):
                    persistence._copilot_claims = {}
                self._claims = persistence._copilot_claims

    def recent_finals(self, meeting_id: str) -> list[dict[str, Any]]:
        # Read the immutable ASR event. transcript_segments may already contain
        # a provider revision by the time a cooldown or manual request fires.
        with self.db._lock:
            rows = self.db._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id=? "
                "AND type='transcript.segment.finalized' ORDER BY seq DESC LIMIT 12",
                (meeting_id,),
            ).fetchall()
        return [json.loads(row[0]) for row in reversed(rows)]

    def automatic_cursor(self, meeting_id: str) -> tuple[int, int]:
        with self.db._lock:
            row = self.db._conn.execute(
                "SELECT COALESCE(json_extract(payload_json,'$.started_at_ms'),occurred_at_ms), "
                "json_extract(payload_json,'$.input_transcript_seq') "
                "FROM meeting_events WHERE meeting_id=? AND type=? "
                "AND json_extract(payload_json,'$.trigger_type')='transcript_delta' "
                "AND json_extract(payload_json,'$.status') IN ('listening','delivered','quiet','error') "
                "ORDER BY seq DESC LIMIT 1",
                (meeting_id, EVENT_TYPE),
            ).fetchone()
        return (int(row[0] or 0), int(row[1] or 0)) if row else (0, 0)

    def history(self, meeting_id: str, last_seq: int) -> dict[str, Any]:
        with self.db._lock:
            rows = self.db._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id=? "
                "AND type=? AND seq<=? ORDER BY seq DESC",
                (meeting_id, EVENT_TYPE, last_seq),
            ).fetchall()
        latest = None
        cards = []
        for row in rows:
            item = self.visible_payload(meeting_id, json.loads(row[0]))
            if latest is None:
                latest = item
            if item.get("card"):
                cards.append(item["card"])
        return {"enabled": True, "latest": latest, "cards": cards}

    def visible_payload(self, meeting_id, payload):
        """A changed workspace or source must not revive obsolete links on reconnect."""
        card = payload.get("card")
        if not card:
            return payload
        # Legacy bridge cards didn't store the trigger or the meeting time span.
        card = {"time_range_ms": None, "user_request": payload.get("user_request"), **card}
        payload = {**payload, "card": card}
        if not card.get("evidence"):
            return payload
        with self.db._lock:
            current = [source for source in card["evidence"]
                       if source_evidence_state(self.db._conn, meeting_id, [source]) == "valid"]
        if len(current) == len(card["evidence"]):
            return payload
        return {**payload, "card": {**card, "grounding_mode": "reference", "evidence": current}}

    def claim(self, meeting_id: str, job_id: str, token: object, *, manual: bool) -> bool:
        """Deduplicate concurrent retries before the first model token, without an outbox write."""
        with self.db._lock:
            if not self._allowed(meeting_id, manual) or self._recorded(meeting_id, job_id):
                return False
            jobs = self._claims.setdefault(meeting_id, {})
            if job_id in jobs:
                return False
            jobs[job_id] = token
            return True

    def _allowed(self, meeting_id, manual):
        row = self.db._conn.execute("SELECT state FROM meetings WHERE id=?", (meeting_id,)).fetchone()
        return bool(row and (row[0] == "live" or (manual and row[0] == "interrupted")))

    def _recorded(self, meeting_id, job_id):
        return self.db._conn.execute(
            "SELECT 1 FROM meeting_events WHERE meeting_id=? AND type=? AND aggregate_id=? "
            "AND json_extract(payload_json,'$.status') IN ('delivered','quiet','error') LIMIT 1",
            (meeting_id, EVENT_TYPE, job_id),
        ).fetchone() is not None

    def owns(self, meeting_id, job_id, token):
        # A purge drops the complete per-meeting dict. No SQLite access on the stream hot path.
        return token is not None and self._claims.get(meeting_id, {}).get(job_id) is token

    def release(self, meeting_id, job_id, token):
        with self.db._lock:
            if self.owns(meeting_id, job_id, token):
                del self._claims[meeting_id][job_id]
                if not self._claims[meeting_id]:
                    del self._claims[meeting_id]

    def publish(self, meeting_id: str, payload: dict[str, Any], token=None) -> bool:
        job_id, status = payload["job_id"], payload["status"]
        if status not in {"delivered", "quiet", "error"}:
            return False
        with self.db._write_transaction():
            if not self.owns(meeting_id, job_id, token) or self._recorded(meeting_id, job_id):
                return False
            if not self._allowed(meeting_id, payload.get("trigger_type") == "user_request"):
                return False
            self.db._append_event_locked(
                meeting_id=meeting_id,
                event_type=EVENT_TYPE,
                aggregate_type="meeting_intelligence",
                aggregate_id=job_id,
                idempotency_key=f"{job_id}:{status}",
                occurred_at_ms=time.time_ns() // 1_000_000,
                correlation_id=meeting_id,
                payload=payload,
            )
        return True
