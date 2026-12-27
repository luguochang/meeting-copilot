from __future__ import annotations

from typing import Any, Mapping

from ..meeting_state_extractor import extract_meeting_state
from .errors import MeetingDeletedError
from .projection_utils import _json_dump, _stable_id
from .validation import _required


class MeetingEventMixin:
    def _next_event_seq_locked(self, meeting_id: str) -> int:
        return int(
            self._conn.execute(
                "SELECT MAX("
                "COALESCE((SELECT latest_seq FROM meetings WHERE id = ?), 0), "
                "COALESCE(MAX(seq), 0)"
                ") + 1 FROM meeting_events WHERE meeting_id = ?",
                (meeting_id, meeting_id),
            ).fetchone()[0]
        )

    def _append_governance_audit_locked(
        self,
        *,
        event_type: str,
        requested_by: str,
        occurred_at_ms: int,
        idempotency_key: str,
        payload: Mapping[str, Any],
        meeting_id: str | None = None,
        deletion_job_id: str | None = None,
        deletion_scope: str | None = None,
        retention_policy: str | None = None,
    ) -> None:
        audit_id = _stable_id("audit", idempotency_key)
        self._conn.execute(
            "INSERT OR IGNORE INTO data_governance_audit_events ("
            "id, event_type, meeting_id, deletion_job_id, deletion_scope, requested_by, "
            "retention_policy, occurred_at_ms, idempotency_key, payload_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                audit_id,
                _required(event_type, "event_type"),
                meeting_id,
                deletion_job_id,
                deletion_scope,
                requested_by,
                retention_policy,
                max(0, int(occurred_at_ms)),
                _required(idempotency_key, "idempotency_key"),
                _json_dump(dict(payload)),
            ),
        )

    def _raise_if_tombstoned_locked(self, meeting_id: str) -> None:
        if (
            self._conn.execute(
                "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            is not None
        ):
            raise MeetingDeletedError(f"meeting was deleted: {meeting_id}")

    def _append_event_locked(
        self,
        *,
        meeting_id: str,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        occurred_at_ms: int,
        idempotency_key: str,
        payload: Mapping[str, Any],
        correlation_id: str | None = None,
        causation_id: str | None = None,
    ) -> int:
        event_seq = self._next_event_seq_locked(meeting_id)
        event_id = _stable_id("evt", meeting_id, idempotency_key)
        self._conn.execute(
            "INSERT INTO meeting_events ("
            "meeting_id, seq, event_id, type, aggregate_type, aggregate_id, "
            "occurred_at_ms, correlation_id, causation_id, idempotency_key, payload_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                meeting_id,
                event_seq,
                event_id,
                event_type,
                aggregate_type,
                aggregate_id,
                occurred_at_ms,
                correlation_id,
                causation_id,
                idempotency_key,
                _json_dump(payload),
            ),
        )
        self._conn.execute(
            "UPDATE meetings SET latest_seq = ?, revision = revision + 1, updated_at_ms = ? WHERE id = ?",
            (event_seq, occurred_at_ms, meeting_id),
        )
        return event_seq

    def _meeting_state_locked(self, meeting_id: str) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? ORDER BY kind, updated_at_ms, entity_id",
            (meeting_id,),
        ).fetchall()
        topic = None
        questions: list[dict[str, Any]] = []
        decisions: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []
        risks: list[dict[str, Any]] = []
        for row in rows:
            entity = self._entity_dict(row)
            if row["kind"] == "current_topic":
                topic = entity
            elif row["kind"] == "open_question":
                questions.append(entity)
            elif row["kind"] == "decision_candidate":
                decisions.append(entity)
            elif row["kind"] == "action_item":
                actions.append(entity)
            elif row["kind"] == "risk":
                risks.append(entity)
        return {
            "current_topic": topic,
            "open_questions": questions[-3:],
            "decision_candidates": decisions,
            "action_items": actions,
            "risks": risks,
        }

    def _update_meeting_state_locked(
        self,
        *,
        meeting_id: str,
        segments: list[Mapping[str, Any]],
        now_ms: int,
        causation_id: str,
    ) -> None:
        if self.semantic_projection_mode == "llm_first":
            # Raw ASR is the source of truth. Formal meeting semantics are
            # committed only through apply_intelligence_response(), after the
            # structured LLM evidence barrier has accepted the response.
            return
        projected = extract_meeting_state(
            segments,
            previous_state=self._meeting_state_locked(meeting_id),
        )
        current_transcript_seq = max(
            (int(segment.get("transcript_seq") or 0) for segment in segments),
            default=0,
        )
        if current_transcript_seq <= 0:
            raise ValueError("meeting state update requires a positive transcript_seq")
        self._project_current_topic_locked(
            projected, meeting_id, current_transcript_seq, now_ms, causation_id,
        )

        self._project_discussion_questions_locked(
            projected, meeting_id, current_transcript_seq, now_ms, causation_id,
        )

        self._project_discussion_facts_locked(
            projected, meeting_id, current_transcript_seq, now_ms, causation_id,
        )

    def _project_current_topic_locked(
        self, projected, meeting_id, current_transcript_seq, now_ms, causation_id,
    ):
        topic = projected.get("current_topic")
        if isinstance(topic, Mapping):
            stored_topic = self._upsert_entity_locked(
                meeting_id,
                "current_topic",
                topic,
                current_transcript_seq=current_transcript_seq,
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.topic.updated",
                aggregate_type="meeting_entity",
                aggregate_id=str(topic["id"]),
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.topic:{causation_id}:{topic['id']}",
                payload={"topic": stored_topic},
                correlation_id=meeting_id,
                causation_id=causation_id,
            )

    def _project_discussion_questions_locked(
        self, projected, meeting_id, current_transcript_seq, now_ms, causation_id,
    ):
        projected_questions = [
            question for question in projected.get("open_questions") or [] if isinstance(question, Mapping)
        ]
        for question in projected_questions:
            if not isinstance(question, Mapping):
                continue
            stored_question = self._upsert_entity_locked(
                meeting_id,
                "open_question",
                question,
                current_transcript_seq=current_transcript_seq,
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.open_question.updated",
                aggregate_type="meeting_entity",
                aggregate_id=str(question["id"]),
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.question:{causation_id}:{question['id']}",
                payload={"question": stored_question},
                correlation_id=meeting_id,
                causation_id=causation_id,
            )

    def _project_discussion_facts_locked(
        self, projected, meeting_id, current_transcript_seq, now_ms, causation_id,
    ):
        for kind, facts, event_type in (
            ("decision_candidate", projected.get("decision_candidates") or [], "meeting.decision.updated"),
            ("action_item", projected.get("action_items") or [], "meeting.action_item.updated"),
            ("risk", projected.get("risks") or [], "meeting.risk.updated"),
        ):
            for fact in facts:
                if not isinstance(fact, Mapping):
                    continue
                stored_fact = self._upsert_entity_locked(
                    meeting_id,
                    kind,
                    fact,
                    current_transcript_seq=current_transcript_seq,
                )
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=event_type,
                    aggregate_type="meeting_entity",
                    aggregate_id=str(fact["id"]),
                    occurred_at_ms=now_ms,
                    idempotency_key=f"meeting.{kind}:{causation_id}:{fact['id']}",
                    payload={"entity": stored_fact, "kind": kind},
                    correlation_id=meeting_id,
                    causation_id=causation_id,
                )
