from __future__ import annotations

import json
from typing import Any, Mapping

from .intelligence_context import intelligence_deadline_at_ms, intelligence_next_attempt_at_ms
from .projection_utils import _stable_id
from .validation import _required


class CoachJobRefreshMixin:
    def enqueue_latest_intelligence(
        self,
        *,
        meeting_id: str,
        superseded_job_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Ensure stale realtime work is followed by one job over current evidence."""

        meeting_id = _required(meeting_id, "meeting_id")
        superseded_job_id = _required(superseded_job_id, "superseded_job_id")
        now_ms = max(0, int(now_ms))
        if self.semantic_projection_mode != "llm_first":
            return None
        with self._write_transaction():
            latest = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
                (meeting_id,),
            ).fetchone()
            if latest is None:
                return None
            paragraph = self._conn.execute(
                "SELECT paragraph.paragraph_id, paragraph.revision "
                "FROM semantic_paragraph_checkpoints mapping "
                "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
                "AND paragraph.paragraph_id = mapping.paragraph_id "
                "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
                (meeting_id, latest["segment_id"]),
            ).fetchone()
            if paragraph is None:
                return None
            existing = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
                "AND id != ? AND status IN ('pending', 'running', 'retry_wait') "
                "AND input_transcript_seq = ? AND input_version = ? "
                "AND evidence_segment_id = ? AND evidence_hash = ? "
                "ORDER BY created_at_ms DESC, id DESC LIMIT 1",
                (
                    meeting_id,
                    superseded_job_id,
                    int(latest["transcript_seq"]),
                    int(paragraph["revision"]),
                    str(latest["segment_id"]),
                    str(latest["evidence_hash"]),
                ),
            ).fetchone()
            if existing is not None:
                return self._job_dict(existing)
            return self._insert_latest_intelligence_locked(meeting_id, latest, paragraph, now_ms)

    def _insert_latest_intelligence_locked(self, meeting_id, latest, paragraph, now_ms):
        job_id = _stable_id(
            "job",
            meeting_id,
            str(latest["segment_id"]),
            str(latest["evidence_hash"]),
            str(paragraph["revision"]),
            "intelligence-refresh",
        )
        self._conn.execute(
            "INSERT OR IGNORE INTO jobs ("
            "id, meeting_id, kind, status, priority, input_transcript_seq, "
            "input_version, evidence_segment_id, evidence_hash, generation_id, "
            "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
            "deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, 'intelligence', 'pending', 110, ?, ?, ?, ?, NULL, ?, 0, 3, ?, ?, ?, ?, ?)",
            (
                job_id,
                meeting_id,
                int(latest["transcript_seq"]),
                int(paragraph["revision"]),
                str(latest["segment_id"]),
                str(latest["evidence_hash"]),
                (
                    f"intelligence-refresh:{meeting_id}:{latest['segment_id']}:"
                    f"{latest['evidence_hash']}:{paragraph['revision']}"
                ),
                intelligence_next_attempt_at_ms(
                    now_ms=now_ms,
                    deadline_at_ms=intelligence_deadline_at_ms(now_ms),
                    debounce_ms=self.intelligence_debounce_ms,
                ),
                intelligence_deadline_at_ms(now_ms),
                now_ms,
                now_ms,
                now_ms,
            ),
        )
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_dict(row) if row is not None else None

    def enqueue_due_coach_refresh(
        self,
        *,
        meeting_id: str,
        decision_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Enqueue one due coach item with or without newer transcript.

        The durable decision event is the work-item record. This method keeps
        the scheduler idempotent across ticks and process restarts, and never
        manufactures a new paragraph merely to satisfy a model request. The
        trigger reference sequence separates persisted task evidence from any
        genuinely newer transcript that may be evaluated by the worker.
        """
        meeting_id = _required(meeting_id, "meeting_id")
        decision_id = _required(decision_id, "decision_id")
        now_ms = max(0, int(now_ms))
        if self.semantic_projection_mode != "llm_first":
            return None
        with self._write_transaction():
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if meeting is None or meeting["state"] != "live":
                return None
            target, superseded = self._find_coach_refresh_target_locked(meeting_id, decision_id)
            if target is None or decision_id in superseded:
                return None
            decision = target["decision"]
            intervention = target["intervention"]
            if decision.get("status") != "intervention" or decision.get("lifecycle_action") != "retain":
                return None
            valid_until = intervention.get("valid_until_ms", decision.get("valid_until_ms"))
            if isinstance(valid_until, bool) or not isinstance(valid_until, int) or valid_until > now_ms:
                return None
            evidence_ids = tuple(
                str(item).strip()
                for item in intervention.get("evidence_segment_ids") or []
                if str(item).strip()
            )
            if not evidence_ids:
                return None
            evidence = self._coach_refresh_evidence_locked(evidence_ids, meeting_id)
            if evidence is None:
                return None
            anchor, paragraph = self._coach_refresh_paragraph_locked(meeting_id, evidence)
            if paragraph is None:
                return None
            return self._enqueue_coach_refresh_anchor_locked(decision_id, anchor, paragraph, meeting_id, evidence, now_ms)

    def _find_coach_refresh_target_locked(self, meeting_id, decision_id):
        rows = self._conn.execute(
            "SELECT seq, payload_json FROM meeting_events WHERE meeting_id = ? "
            "AND type = 'meeting.intelligence.applied' ORDER BY seq ASC",
            (meeting_id,),
        ).fetchall()
        target: dict[str, Any] | None = None
        superseded: set[str] = set()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            decision = payload.get("coach_decision")
            if not isinstance(decision, Mapping):
                continue
            current_id = str(decision.get("decision_id") or "").strip()
            previous_id = str(decision.get("supersedes_decision_id") or "").strip()
            if previous_id:
                superseded.add(previous_id)
            if current_id != decision_id:
                continue
            intervention = payload.get("coach_intervention")
            if not isinstance(intervention, Mapping):
                continue
            target = {
                "decision": dict(decision),
                "intervention": dict(intervention),
                "event_seq": int(row["seq"]),
            }
        return target, superseded

    def _coach_refresh_evidence_locked(self, evidence_ids, meeting_id):
        placeholders = ",".join("?" for _ in evidence_ids)
        evidence = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id IN ("
            + placeholders + ") AND duplicate_of_segment_id IS NULL "
            "ORDER BY transcript_seq DESC LIMIT 1",
            (meeting_id, *evidence_ids),
        ).fetchone()
        return evidence

    def _coach_refresh_paragraph_locked(self, meeting_id, evidence):
        latest = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        anchor = (
            latest
            if latest is not None
            and int(latest["transcript_seq"] or 0) > int(evidence["transcript_seq"] or 0)
            else evidence
        )
        paragraph = self._conn.execute(
            "SELECT paragraph.paragraph_id, paragraph.revision "
            "FROM semantic_paragraph_checkpoints mapping "
            "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
            "AND paragraph.paragraph_id = mapping.paragraph_id "
            "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
            (meeting_id, anchor["segment_id"]),
        ).fetchone()
        return anchor, paragraph

    def _enqueue_coach_refresh_anchor_locked(
        self, decision_id, anchor, paragraph, meeting_id, evidence, now_ms,
    ):
        idempotency_key = (
            f"intelligence:task_due:{decision_id}:{anchor['segment_id']}:"
            f"{anchor['evidence_hash']}:{paragraph['revision']}"
        )
        existing = self._conn.execute(
            "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
            "AND idempotency_key = ? LIMIT 1", (meeting_id, idempotency_key)
        ).fetchone()
        if existing is not None:
            return self._job_dict(existing)
        job_id = _stable_id("job", meeting_id, idempotency_key)
        self._conn.execute(
            "INSERT OR IGNORE INTO jobs ("
            "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
            "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, "
            "trigger_reference_seq, idempotency_key, attempts, "
            "max_attempts, next_attempt_at_ms, deadline_at_ms, final_committed_at_ms, "
            "created_at_ms, updated_at_ms"
            ") VALUES (?, ?, 'intelligence', 'pending', 105, ?, ?, ?, ?, NULL, "
            "'task_due', ?, ?, ?, 0, 3, ?, ?, ?, ?, ?)",
            (
                job_id,
                meeting_id,
                int(anchor["transcript_seq"]),
                int(paragraph["revision"]),
                str(anchor["segment_id"]),
                str(anchor["evidence_hash"]),
                decision_id,
                int(evidence["transcript_seq"]),
                idempotency_key,
                intelligence_next_attempt_at_ms(
                    now_ms=now_ms,
                    deadline_at_ms=intelligence_deadline_at_ms(now_ms),
                    debounce_ms=self.intelligence_debounce_ms,
                ),
                intelligence_deadline_at_ms(now_ms),
                now_ms,
                now_ms,
                now_ms,
            ),
        )
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_dict(row) if row is not None else None
