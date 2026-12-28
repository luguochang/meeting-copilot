from __future__ import annotations

from typing import Mapping

from .errors import IntelligenceEvidenceSuperseded, IntelligenceProjectionError
from .projection_utils import _bounded_confidence, _compact_evidence, _entity_content_key
from .validation import _required


class IntelligenceDiscussionMixin:
    def _project_intelligence_discussion_locked(self, publication, request):
        self._mark_intelligence_no_change_locked(publication, request)

        frozen_state_evidence = self._prepare_intelligence_state_locked(publication, request)

        self._validate_intelligence_state_changes_locked(request, frozen_state_evidence)

        self._filter_intelligence_state_changes_locked(request, publication)

        self._apply_intelligence_state_changes_locked(request, publication)

        self._project_intelligence_topic_locked(request, publication)

    def _prepare_intelligence_state_locked(self, publication, request):
        publication.state_change_count = 0
        publication.current_seq = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(transcript_seq), 0) FROM transcript_segments WHERE meeting_id = ?",
                (request.meeting_id,),
            ).fetchone()[0]
        )
        if publication.current_seq <= 0:
            raise IntelligenceProjectionError("intelligence response requires transcript evidence")

        frozen_state_evidence = {item["segment_id"]: (item["revision"], item["evidence_hash"])
            for item in request.metadata.get("evidence") or []} if request.state_only else {}
        if request.state_only and isinstance(request.topic, Mapping):
            for source_id in request.topic.get("evidence_segment_ids") or []:
                source = self._conn.execute("SELECT revision,evidence_hash FROM transcript_segments WHERE meeting_id=? AND segment_id=?",
                    (request.meeting_id, source_id)).fetchone()
                if source is None or frozen_state_evidence.get(source_id) != (int(source["revision"]), source["evidence_hash"]):
                    raise IntelligenceEvidenceSuperseded("discussion topic evidence is outside frozen input")
        return frozen_state_evidence

    def _validate_intelligence_state_changes_locked(self, request, frozen_state_evidence):
        # Validate every declared operation before selectively rejecting an
        # unproven closure. Bad schema/quotes remain atomic failures.
        for index, raw_change in enumerate(request.changes):
            if not isinstance(raw_change, Mapping):
                raise IntelligenceProjectionError(f"state change {index} is invalid")
            kind = {
                "decision": "decision_candidate",
                "action_item": "action_item",
                "risk": "risk",
                "open_question": "open_question",
            }.get(str(raw_change.get("type") or "").strip())
            if kind is None:
                raise IntelligenceProjectionError(f"state change {index} has unsupported type")
            operation = str(raw_change.get("operation") or "").strip()
            if operation not in {"add", "update", "resolve"}:
                raise IntelligenceProjectionError(f"state change {index} has unsupported operation")
            _required(str(raw_change.get("item_id") or ""), "item_id")
            _required(str(raw_change.get("content") or ""), "content")
            evidence_ids = raw_change.get("evidence_segment_ids")
            if not isinstance(evidence_ids, list) or not evidence_ids:
                raise IntelligenceProjectionError(f"state change {index} has no evidence IDs")
            quote = _required(str(raw_change.get("evidence_quote") or ""), "evidence_quote")
            normalized_quote = _compact_evidence(quote)
            evidence_rows = []
            for evidence_id in evidence_ids:
                row = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (request.meeting_id, str(evidence_id)),
                ).fetchone()
                if row is None:
                    raise IntelligenceProjectionError(
                        f"state change {index} references unknown evidence: {evidence_id}"
                    )
                if request.state_only and frozen_state_evidence.get(str(evidence_id)) != (int(row["revision"]), row["evidence_hash"]):
                    raise IntelligenceEvidenceSuperseded("discussion state operation evidence is outside frozen input")
                evidence_rows.append(row)
            # The intelligence prompt uses canonical normalized_text. The
            # durable barrier must therefore accept a verbatim quote from
            # that exact model-visible text while still allowing a quote
            # from the preserved raw ASR text for backwards compatibility.
            if not any(
                normalized_quote in _compact_evidence(str(row["normalized_text"]))
                or normalized_quote in _compact_evidence(str(row["text"]))
                for row in evidence_rows
            ):
                raise IntelligenceProjectionError(f"state change {index} evidence quote is not present")

    def _filter_intelligence_state_changes_locked(self, request, publication):
        if request.state_only:
            # One effective topic drives both formal entities and the
            # historical discussion lifecycle. An interlude must not be
            # stored as a topic switch in only one of those projections.
            request.topic = self._attention_topic_update_locked(
                meeting_id=request.meeting_id, topic_update=request.topic,
                attention=request.response.get("current_attention"), metadata=request.metadata,
            )
        if not request.participation or request.state_only:
            request.changes, publication.state = self._filter_question_closures_locked(
                meeting_id=request.meeting_id, changes=request.changes, topic_update=request.topic,
                state_request_metadata=request.metadata if request.state_only else None)

    def _apply_intelligence_state_changes_locked(self, request, publication):
        for raw_change in request.changes:
            kind = {"decision": "decision_candidate", "action_item": "action_item",
                    "risk": "risk", "open_question": "open_question"}[str(raw_change["type"]).strip()]
            operation = str(raw_change["operation"]).strip()
            requested_entity_id = _required(str(raw_change["item_id"]), "item_id")
            entity_id = requested_entity_id
            text = _required(str(raw_change["content"]), "content")
            evidence_ids = raw_change["evidence_segment_ids"]
            quote = _required(str(raw_change["evidence_quote"]), "evidence_quote")
            declared_status = str(raw_change.get("status") or "").strip()
            if request.state_only and kind == "decision_candidate" and declared_status.lower() == "confirmed":
                # This source-validated declaration is a known background
                # fact. Keep raw_changes for discussion memory below, but
                # do not create or rewrite a formal (possibly human) decision.
                continue
            entity_id, deduplicated = self._deduplicate_intelligence_entity_locked(entity_id, operation, kind, publication, text, request, requested_entity_id)
            status = self._intelligence_entity_status_locked(request, entity_id, declared_status, operation, kind)
            confidence = _bounded_confidence(raw_change.get("confidence"))
            entity = {
                "id": entity_id,
                "text": text,
                "status": status,
                "confidence": confidence,
                "evidence": {
                    "segment_id": str(evidence_ids[0]),
                    "segment_ids": [str(item) for item in evidence_ids],
                    "quote": quote,
                    "source": "llm_first",
                },
                "evidence_segment_ids": [str(item) for item in evidence_ids],
                "owner": raw_change.get("owner"),
                "deadline": raw_change.get("deadline"),
                "updated_at_ms": request.now_ms,
            }
            stored = self._upsert_entity_locked(
                request.meeting_id,
                kind,
                entity,
                current_transcript_seq=publication.current_seq,
            )
            self._append_intelligence_entity_event_locked(kind, request, entity_id, operation, stored, deduplicated, requested_entity_id, quote)
            publication.state_change_count += 1

    def _deduplicate_intelligence_entity_locked(
        self, entity_id, operation, kind, publication, text, request, requested_entity_id,
    ):
        deduplicated = False
        # Question IDs name an audited question, not merely equivalent
        # prose. Content dedup must not substitute a different owner.
        if operation == "add" and not (kind == "open_question" and publication.state is not None):
            content_key = _entity_content_key(text)
            for candidate in self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND kind = ? "
                "ORDER BY first_seen_seq, entity_id",
                (request.meeting_id, kind),
            ).fetchall():
                if _entity_content_key(candidate["text"]) == content_key:
                    entity_id = str(candidate["entity_id"])
                    deduplicated = entity_id != requested_entity_id
                    break
        return entity_id, deduplicated

    def _intelligence_entity_status_locked(self, request, entity_id, declared_status, operation, kind):
        existing = self._conn.execute(
            "SELECT status FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (request.meeting_id, entity_id),
        ).fetchone()
        status = declared_status or (
            "done"
            if operation == "resolve" and kind == "action_item"
            else "answered"
            if operation == "resolve" and kind == "open_question"
            else "resolved"
            if operation == "resolve"
            else str(existing["status"])
            if existing is not None
            else "candidate"
        )
        if request.state_only and kind == "decision_candidate" and operation in {"add", "update"} and declared_status.lower() == "adopted":
            # Only the formal entity uses its existing confirmed label;
            # the accepted declaration and semantic memory stay adopted.
            status = "confirmed"
        return status

    def _append_intelligence_entity_event_locked(
        self, kind, request, entity_id, operation, stored, deduplicated, requested_entity_id, quote,
    ):
        event_type = {
            "current_topic": "meeting.topic.updated",
            "open_question": "meeting.open_question.updated",
            "decision_candidate": "meeting.decision.updated",
            "action_item": "meeting.action_item.updated",
            "risk": "meeting.risk.updated",
        }[kind]
        self._append_event_locked(
            meeting_id=request.meeting_id,
            event_type=event_type,
            aggregate_type="meeting_entity",
            aggregate_id=entity_id,
            occurred_at_ms=request.now_ms,
            idempotency_key=f"meeting.intelligence.{kind}:{request.job_id}:{entity_id}:{operation}",
            payload={
                "entity": stored,
                "operation": operation,
                "deduplicated": deduplicated,
                "requested_item_id": requested_entity_id,
                "evidence_quote": quote,
                "source": "llm_first",
            },
            correlation_id=request.meeting_id,
            causation_id=request.job_id,
        )

    def _project_intelligence_topic_locked(self, request, publication):
        previous_topic = self._meeting_state_locked(request.meeting_id).get("current_topic") or {}
        if isinstance(request.topic, Mapping) and str(request.topic.get("operation") or "").strip() != "noop":
            topic_title = _required(str(request.topic.get("title") or ""), "topic.title")
            topic_summary = _required(str(request.topic.get("summary") or ""), "topic.summary")
            topic = self._upsert_entity_locked(
                request.meeting_id,
                "current_topic",
                {
                    "id": "current-topic",
                    "text": topic_title,
                    "status": "active",
                    "confidence": 1.0,
                    "evidence": {"summary": topic_summary, "source": "llm_first"},
                    "evidence_segment_ids": [],
                    "updated_at_ms": request.now_ms,
                },
                current_transcript_seq=publication.current_seq,
            )
            self._append_event_locked(
                meeting_id=request.meeting_id,
                event_type="meeting.topic.updated",
                aggregate_type="meeting_entity",
                aggregate_id="current-topic",
                occurred_at_ms=request.now_ms,
                idempotency_key=f"meeting.intelligence.topic:{request.job_id}",
                payload={"topic": topic, "summary": topic_summary, "source": "llm_first"},
                correlation_id=request.meeting_id,
                causation_id=request.job_id,
            )

        if not request.participation or request.state_only:
            self._observe_discussion_semantics_locked(meeting_id=request.meeting_id, topic_update=request.topic,
                                                      state_changes=request.changes, previous_topic_title=str(previous_topic.get("text") or ""),
                                                      current_seq=int(request.metadata["anchor_seq"]) if request.state_only else publication.current_seq, now_ms=request.now_ms,
                                                      excluding_job_id=request.job_id if request.state_only else None,
                                                      state_request_metadata=request.metadata if request.state_only else None,
                                                      state_attention=request.response.get("current_attention") if request.state_only else None)
            self._mark_discussion_semantic_checked_locked(request.meeting_id, int(request.metadata["anchor_seq"]) if request.state_only else publication.current_seq, request.now_ms)
            if request.state_only:
                # Attention-only/noop responses still update in this same
                # transaction; invalid references roll all entities back.
                publication.attention = self._apply_current_attention_locked(
                    meeting_id=request.meeting_id, attention=request.response.get("current_attention"),
                    metadata=request.metadata, now_ms=request.now_ms, excluding_job_id=request.job_id,
                )
