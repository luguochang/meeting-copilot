from __future__ import annotations

from typing import Any, Mapping

from .errors import IntelligenceEvidenceSuperseded, IntelligenceProjectionError
from .projection_utils import _project_terminal_correction_status
from .validation import _required


class MeetingTranscriptsMixin:

    def meeting_exists(self, meeting_id: str) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                is not None
            )

    def is_meeting_tombstoned(self, meeting_id: str) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()
                is not None
            )

    def list_transcript_segments(
        self,
        meeting_id: str,
        *,
        after_transcript_seq: int = 0,
        limit: int = 200,
        include_source_duplicates: bool = False,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        after_transcript_seq = max(0, int(after_transcript_seq))
        limit = int(limit)
        if not 1 <= limit <= 1_000:
            raise ValueError("limit must be between 1 and 1000")
        with self._lock:
            duplicate_filter = "" if include_source_duplicates else "AND duplicate_of_segment_id IS NULL "
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND transcript_seq > ? " + duplicate_filter + "ORDER BY transcript_seq LIMIT ?",
                (meeting_id, after_transcript_seq, limit + 1),
            ).fetchall()
            meeting = self._conn.execute("SELECT state FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            active_correction = self._conn.execute(
                "SELECT 1 FROM jobs WHERE meeting_id=? AND kind='correction' AND status IN ('pending','running','retry_wait') LIMIT 1",
                (meeting_id,),
            ).fetchone() is not None
        has_more = len(rows) > limit
        visible = rows[:limit]
        segments = [self._segment_dict(row) for row in visible]
        _project_terminal_correction_status(segments,
            meeting_state=str(meeting["state"] if meeting is not None else "unknown"), active_correction=active_correction)
        return {
            "meeting_id": meeting_id,
            "after_transcript_seq": after_transcript_seq,
            "segments": segments,
            "include_source_duplicates": bool(include_source_duplicates),
            "has_more": has_more,
            "next_after_transcript_seq": (segments[-1]["transcript_seq"] if segments else after_transcript_seq),
        }

    def list_semantic_paragraphs(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? ORDER BY start_ms, paragraph_id",
                (meeting_id,),
            ).fetchall()
            mappings = self._conn.execute(
                "SELECT paragraph_id, checkpoint_id FROM semantic_paragraph_checkpoints "
                "WHERE meeting_id = ? ORDER BY paragraph_id, ordinal",
                (meeting_id,),
            ).fetchall()
        checkpoint_ids: dict[str, list[str]] = {}
        for mapping in mappings:
            checkpoint_ids.setdefault(str(mapping["paragraph_id"]), []).append(str(mapping["checkpoint_id"]))
        return {
            "meeting_id": meeting_id,
            "paragraphs": [
                self._semantic_paragraph_dict(
                    row,
                    checkpoint_ids=checkpoint_ids.get(str(row["paragraph_id"]), []),
                )
                for row in rows
            ],
        }

    def _validate_host_coach_evidence_locked(
        self, meeting_id: str, evidence: Any, intervention: Mapping[str, Any],
    ) -> None:
        """Called inside the projection write transaction, never as a preflight."""
        if not isinstance(evidence, list) or not 1 <= len(evidence) <= 6:
            raise IntelligenceProjectionError("invalid host evidence snapshot")
        meeting = self._conn.execute("SELECT state FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if meeting is None or meeting["state"] != "live":
            raise IntelligenceEvidenceSuperseded("host evidence meeting is no longer live")
        cited = set(intervention.get("evidence_segment_ids") or [])
        seen: set[str] = set()
        fields = ("revision", "evidence_hash", "normalized_text", "source_track", "correction_status",
                  "transcript_seq", "started_at_ms", "ended_at_ms")
        for item in evidence:
            if not isinstance(item, Mapping):
                raise IntelligenceProjectionError("invalid host evidence item")
            segment_id = item.get("segment_id")
            if not isinstance(segment_id, str) or segment_id not in cited or segment_id in seen:
                raise IntelligenceProjectionError("host evidence must uniquely reference cited segments")
            seen.add(segment_id)
            row = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ? "
                "AND duplicate_of_segment_id IS NULL", (meeting_id, segment_id),
            ).fetchone()
            if row is None or any(field not in item or row[field] != item[field] for field in fields):
                raise IntelligenceEvidenceSuperseded("host evidence changed before projection")

    def query_live_coach_evidence(
        self, meeting_id: str, *, query: str | None = None,
        segment_ids: tuple[str, ...] = (), limit: int = 6,
        include_neighbors: bool = False,
    ) -> list[dict[str, Any]]:
        """Host-only lookup; callers bind meeting_id, never take it from a tool."""
        meeting_id = _required(meeting_id, "meeting_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 6:
            raise ValueError("evidence limit must be between 1 and 6")
        if query is not None:
            if segment_ids or not isinstance(query, str) or not 2 <= len(query.strip()) <= 160:
                raise ValueError("evidence query must contain 2 to 160 characters")
            # Literal phrase matching makes wildcard/SQL-looking input ordinary text.
            predicate = "instr(lower(normalized_text), lower(?)) > 0"
            parameters: tuple[Any, ...] = (query.strip(),)
        else:
            if not segment_ids or len(segment_ids) > 6 or any(not isinstance(i, str) or not i for i in segment_ids):
                raise ValueError("evidence lookup requires 1 to 6 segment ids")
            predicate = "segment_id IN (" + ",".join("?" for _ in segment_ids) + ")"
            parameters = tuple(segment_ids)
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,),
            ).fetchone()
            if meeting is None or meeting["state"] != "live":
                raise ValueError("coach evidence requires a live meeting")
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL AND " + predicate
                + " ORDER BY transcript_seq DESC LIMIT ?",
                (meeting_id, *parameters, limit),
            ).fetchall()
            result = [self._segment_dict(row) for row in rows]
            if include_neighbors and result:
                ids = {item["segment_id"] for item in result}
                seqs = [item["transcript_seq"] for item in result]
                lo, hi = max(0, min(seqs) - 1), max(seqs) + 1
                nearby = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                    "AND duplicate_of_segment_id IS NULL AND transcript_seq BETWEEN ? AND ? "
                    "ORDER BY transcript_seq ASC LIMIT 12", (meeting_id, lo, hi),
                ).fetchall()
                for row in nearby:
                    item = self._segment_dict(row)
                    if item["segment_id"] not in ids:
                        item["evidence_relation"] = "neighbor"
                        result.append(item)
            return result

    def read_live_coach_evidence_span(
        self, meeting_id: str, *, segment_id: str,
        before: int = 1, after: int = 1,
    ) -> list[dict[str, Any]]:
        """Read one live transcript segment and a bounded current neighborhood.

        This is deliberately separate from keyword search: a search result is a
        locator, while this method is the host-owned read of the exact current
        revision that can be cited by a Pi run.  The meeting and live-state
        checks remain inside the persistence lock so a closed/tombstoned
        meeting cannot leak a late span.
        """
        meeting_id = _required(meeting_id, "meeting_id")
        segment_id = _required(segment_id, "segment_id")
        if any(isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3
               for value in (before, after)):
            raise ValueError("transcript span bounds must be integers between 0 and 3")
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,),
            ).fetchone()
            if meeting is None or meeting["state"] != "live":
                raise ValueError("coach evidence requires a live meeting")
            target = self._conn.execute(
                "SELECT transcript_seq FROM transcript_segments "
                "WHERE meeting_id = ? AND segment_id = ? "
                "AND duplicate_of_segment_id IS NULL",
                (meeting_id, segment_id),
            ).fetchone()
            if target is None:
                raise KeyError(f"transcript segment not found: {meeting_id}/{segment_id}")
            sequence = int(target["transcript_seq"])
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL AND transcript_seq BETWEEN ? AND ? "
                "ORDER BY transcript_seq ASC",
                (meeting_id, max(0, sequence - before), sequence + after),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                item = self._segment_dict(row)
                if item["segment_id"] != segment_id:
                    item["evidence_relation"] = "neighbor"
                result.append(item)
            return result

    def get_transcript_segment(
        self,
        meeting_id: str,
        segment_id: str,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        segment_id = _required(segment_id, "segment_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (meeting_id, segment_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"transcript segment not found: {meeting_id}/{segment_id}")
        return self._segment_dict(row)
