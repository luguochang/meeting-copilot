from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence

from ..discussion_persistence import participation_request
from .intelligence_context import deep_intelligence_deadline_at_ms
from .projection_utils import _json_dump, _stable_id
from .validation import _required


class CoachJobRequestsMixin:
    def enqueue_user_coach_request(
        self,
        *,
        meeting_id: str,
        user_request: str,
        idempotency_key: str,
        now_ms: int,
        answer_id: str | None = None,
        intent: str | None = None,
        topic_id: str | None = None,
        expected_basis_revision: int | None = None,
        selected_segment_ids: Sequence[str] = (),
        source_evidence: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        """Persist one explicit live-meeting coach request over current evidence."""

        meeting_id = _required(meeting_id, "meeting_id")
        intent, user_request = participation_request(intent, user_request)
        if not user_request:
            raise ValueError("user_request must not be empty")
        if len(user_request) > 4_000:
            raise ValueError("user_request must not exceed 4000 characters")
        idempotency_key = _required(idempotency_key, "idempotency_key")
        if len(idempotency_key) > 240 or any(ord(character) < 32 for character in idempotency_key):
            raise ValueError("idempotency_key is invalid")
        now_ms = max(0, int(now_ms))
        answer_id = str(answer_id or "").strip() or None
        fingerprint = hashlib.sha256(_json_dump({"intent": intent, "request": user_request, "answer_id": answer_id,
                                                 "topic_id": topic_id, "expected_basis_revision": expected_basis_revision,
                                                 "selected_segment_ids": list(selected_segment_ids)}).encode()).hexdigest()
        if self.semantic_projection_mode != "llm_first":
            raise ValueError("realtime coach requires llm_first semantic projection")
        with self._write_transaction():
            self._require_live_coach_meeting_locked(meeting_id)
            existing = self._conn.execute(
                "SELECT * FROM jobs WHERE idempotency_key = ? LIMIT 1",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if str(existing["meeting_id"]) != meeting_id or str(existing["kind"]) != "intelligence":
                    raise ValueError("idempotency_key is already used by another job")
                prior_metadata = json.loads(existing["request_context_json"] or "{}")
                if intent is not None and prior_metadata.get("request_fingerprint") != fingerprint:
                    raise RuntimeError("participation idempotency conflict")
                return self._job_dict(existing)
            latest, paragraph = self._user_coach_evidence_locked(answer_id, intent, meeting_id)
            request_metadata = self._freeze_user_coach_request_locked(intent, meeting_id, now_ms, user_request, topic_id, expected_basis_revision, selected_segment_ids, source_evidence, fingerprint, answer_id)
            return self._insert_user_coach_job_locked(user_request, meeting_id, idempotency_key, answer_id, now_ms, latest, paragraph, request_metadata)

    def _require_live_coach_meeting_locked(self, meeting_id):
        meeting = self._conn.execute(
            "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
        ).fetchone()
        if meeting is None:
            raise KeyError(f"meeting not found: {meeting_id}")
        if str(meeting["state"]) != "live":
            raise ValueError("meeting is not live")

    def _user_coach_evidence_locked(self, answer_id, intent, meeting_id):
        answer = None
        if answer_id is not None and intent is None:
            answer = self._conn.execute(
                "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ? "
                "AND kind = 'answer' AND status = 'committed'",
                (meeting_id, answer_id),
            ).fetchone()
            if answer is None:
                raise ValueError("committed answer not found")
        latest = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            "AND segment_id = ? AND duplicate_of_segment_id IS NULL"
            if answer is not None
            else "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
            (meeting_id, str(answer["evidence_segment_id"]))
            if answer is not None
            else (meeting_id,),
        ).fetchone()
        if latest is None:
            raise ValueError("当前会议还没有可供教练分析的文字")
        paragraph = self._conn.execute(
            "SELECT paragraph.revision FROM semantic_paragraph_checkpoints mapping "
            "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
            "AND paragraph.paragraph_id = mapping.paragraph_id "
            "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
            (meeting_id, latest["segment_id"]),
        ).fetchone()
        if paragraph is None:
            raise ValueError("当前会议文字尚未形成可验证的语义段落")
        return latest, paragraph

    def _freeze_user_coach_request_locked(
        self, intent, meeting_id, now_ms, user_request, topic_id, expected_basis_revision, selected_segment_ids, source_evidence, fingerprint, answer_id,
    ):
        request_metadata = {}
        if intent is not None:
            request_metadata = self._freeze_participation_locked(
                meeting_id=meeting_id, now_ms=now_ms, intent=intent, user_request=user_request,
                topic_id=topic_id, expected_basis_revision=expected_basis_revision,
                selected_segment_ids=selected_segment_ids, source_evidence=source_evidence,
            )
            request_metadata["request_fingerprint"] = fingerprint
            request_metadata["preempted_job_ids"] = self._preempt_automatic_analysis_locked(meeting_id, now_ms)
            self._bound_participation_packet(request_metadata)
        if answer_id is not None:
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = 'superseded_by_user_request', "
                "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
                "WHERE meeting_id = ? AND kind = 'intelligence' "
                "AND trigger_type = 'answer_ready' AND work_item_id = ? "
                "AND status IN ('pending', 'retry_wait')",
                (now_ms, now_ms, meeting_id, answer_id),
            )
        return request_metadata

    def _insert_user_coach_job_locked(
        self, user_request, meeting_id, idempotency_key, answer_id, now_ms, latest, paragraph, request_metadata,
    ):
        request_hash = hashlib.sha256(user_request.encode("utf-8")).hexdigest()[:24]
        job_id = _stable_id("job", meeting_id, "user_request", idempotency_key)
        generation_id = f"user-request:{meeting_id}:{answer_id or 'meeting'}:{request_hash}"
        deadline_at_ms = deep_intelligence_deadline_at_ms(now_ms)
        self._conn.execute(
            "INSERT INTO jobs ("
            "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
            "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, "
            "trigger_reference_seq, user_request, idempotency_key, attempts, max_attempts, "
            "next_attempt_at_ms, deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms,request_context_json"
            ") VALUES (?, ?, 'intelligence', 'pending', 130, ?, ?, ?, ?, ?, 'user_request', ?, ?, ?, ?, 0, 3, ?, ?, ?, ?, ?, ?)",
            (
                job_id,
                meeting_id,
                int(latest["transcript_seq"]),
                int(paragraph["revision"]),
                str(latest["segment_id"]),
                str(latest["evidence_hash"]),
                generation_id,
                answer_id or job_id,
                int(latest["transcript_seq"]),
                user_request,
                idempotency_key,
                now_ms,
                deadline_at_ms,
                now_ms,
                now_ms,
                now_ms,
                _json_dump(request_metadata),
            ),
        )
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_dict(row)

    def enqueue_answer_coach_request(
        self,
        *,
        meeting_id: str,
        answer_id: str,
        now_ms: int,
    ) -> dict[str, Any]:
        """Queue Pi's automatic second pass after a Fast Answer is committed."""

        meeting_id = _required(meeting_id, "meeting_id")
        answer_id = _required(answer_id, "answer_id")
        now_ms = max(0, int(now_ms))
        if self.semantic_projection_mode != "llm_first":
            raise ValueError("answer coaching requires llm_first semantic projection")
        with self._write_transaction():
            answer, segment, paragraph = self._answer_coach_evidence_locked(meeting_id, answer_id)
            idempotency_key = f"intelligence:answer_ready:{answer_id}"
            existing = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
                "AND idempotency_key = ? LIMIT 1",
                (meeting_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return self._job_dict(existing)
            return self._insert_answer_coach_job_locked(meeting_id, answer_id, now_ms, segment, paragraph, idempotency_key)

    def _answer_coach_evidence_locked(self, meeting_id, answer_id):
        meeting = self._conn.execute(
            "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
        ).fetchone()
        if meeting is None:
            raise KeyError(f"meeting not found: {meeting_id}")
        if str(meeting["state"]) != "live":
            raise ValueError("meeting is not live")
        answer = self._conn.execute(
            "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ? "
            "AND kind = 'answer' AND status = 'committed'",
            (meeting_id, answer_id),
        ).fetchone()
        if answer is None:
            raise ValueError("committed answer not found")
        segment = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ? "
            "AND duplicate_of_segment_id IS NULL",
            (meeting_id, answer["evidence_segment_id"]),
        ).fetchone()
        if segment is None:
            raise ValueError("answer evidence segment not found")
        paragraph = self._conn.execute(
            "SELECT paragraph.revision FROM semantic_paragraph_checkpoints mapping "
            "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
            "AND paragraph.paragraph_id = mapping.paragraph_id "
            "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
            (meeting_id, segment["segment_id"]),
        ).fetchone()
        if paragraph is None:
            raise ValueError("answer evidence has no semantic paragraph")
        return answer, segment, paragraph

    def _insert_answer_coach_job_locked(
        self, meeting_id, answer_id, now_ms, segment, paragraph, idempotency_key,
    ):
        job_id = _stable_id("job", meeting_id, "answer_ready", answer_id)
        deadline_at_ms = deep_intelligence_deadline_at_ms(now_ms)
        self._conn.execute(
            "INSERT INTO jobs ("
            "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
            "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, "
            "trigger_reference_seq, idempotency_key, attempts, max_attempts, "
            "next_attempt_at_ms, deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, 'intelligence', 'pending', 125, ?, ?, ?, ?, ?, 'answer_ready', "
            "?, ?, ?, 0, 3, ?, ?, ?, ?, ?)",
            (
                job_id,
                meeting_id,
                int(segment["transcript_seq"]),
                int(paragraph["revision"]),
                str(segment["segment_id"]),
                str(segment["evidence_hash"]),
                f"answer-ready:{answer_id}",
                answer_id,
                int(segment["transcript_seq"]),
                idempotency_key,
                now_ms,
                deadline_at_ms,
                now_ms,
                now_ms,
                now_ms,
            ),
        )
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_dict(row)
