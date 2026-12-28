from __future__ import annotations

import json
import time
from typing import Any, Mapping, Sequence

from ..knowledge_context import source_evidence_state
from .projection_utils import _json_dump
from .validation import _required


class EntityStorageMixin:
    def _upsert_entity_locked(
        self,
        meeting_id: str,
        kind: str,
        entity: Mapping[str, Any],
        *,
        current_transcript_seq: int,
    ) -> dict[str, Any]:
        entity_id = str(entity["id"])
        status = str(entity.get("status") or "unknown")
        text = str(entity["text"])
        confidence = float(entity.get("confidence") or 0.0)
        evidence = entity.get("evidence") if isinstance(entity.get("evidence"), Mapping) else {}
        evidence_items = entity.get("evidence_items")
        if not isinstance(evidence_items, list):
            evidence_items = [evidence] if evidence else []
        updated_at_ms = entity.get("updated_at_ms")
        existing = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, entity_id),
        ).fetchone()
        evidence_json, structured_evidence_json, status = self._merge_entity_evidence(
            entity, existing, evidence_items, status, evidence,
        )
        owner, deadline, mitigation, changed = self._resolve_entity_changes(
            entity, existing, kind, status, text, confidence, structured_evidence_json, evidence_json,
            updated_at_ms,
        )
        version = 1 if existing is None else int(existing["version"]) + int(changed)
        first_seen_seq = current_transcript_seq if existing is None else int(existing["first_seen_seq"])
        last_updated_seq = current_transcript_seq if existing is None or changed else int(existing["last_updated_seq"])
        self._write_entity_row_locked(
            meeting_id, entity_id, kind, status, text, confidence, structured_evidence_json,
            evidence_json, owner, deadline, mitigation, updated_at_ms, version, first_seen_seq,
            last_updated_seq,
        )
        if existing is not None and changed:
            from ..source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "meeting_entity", entity_id,
                                     max(0, int(updated_at_ms)) if updated_at_ms is not None else int(time.time() * 1000),
                                     source_meeting_id=meeting_id)
        row = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, entity_id),
        ).fetchone()
        return self._entity_dict(row)

    def _merge_entity_evidence(self, entity, existing, evidence_items, status, evidence):
        evidence_segment_ids = list(entity.get("evidence_segment_ids") or [])
        if existing is not None:
            evidence_segment_ids = list(
                dict.fromkeys(
                    [
                        *json.loads(existing["evidence_segment_ids_json"]),
                        *evidence_segment_ids,
                    ]
                )
            )
            old_evidence = json.loads(existing["evidence_json"] or "{}")
            old_evidence_items = [old_evidence] if old_evidence else []
            if isinstance(evidence_items, list):
                evidence_items = [*old_evidence_items, *evidence_items]
            if existing["status"] in {"confirmed", "dismissed"}:
                status = str(existing["status"])
        evidence_items = list(dict.fromkeys(_json_dump(item) for item in evidence_items))
        evidence_items_value = [json.loads(item) for item in evidence_items]
        if evidence_items_value:
            evidence = evidence_items_value[-1]
        evidence_json = _json_dump(evidence_segment_ids)
        structured_evidence_json = _json_dump(evidence)
        return evidence_json, structured_evidence_json, status

    def _resolve_entity_changes(
        self, entity, existing, kind, status, text, confidence, structured_evidence_json, evidence_json,
        updated_at_ms,
    ):
        owner = entity.get("owner")
        deadline = entity.get("deadline")
        mitigation = entity.get("mitigation")
        if existing is not None:
            owner = owner if owner is not None else existing["owner"]
            deadline = deadline if deadline is not None else existing["deadline"]
            mitigation = mitigation if mitigation is not None else existing["mitigation"]
        changed = existing is None or any(
            existing[field] != value
            for field, value in (
                ("kind", kind),
                ("status", status),
                ("text", text),
                ("confidence", confidence),
                ("evidence_json", structured_evidence_json),
                ("evidence_segment_ids_json", evidence_json),
                ("owner", owner),
                ("deadline", deadline),
                ("mitigation", mitigation),
                ("updated_at_ms", updated_at_ms),
            )
        )
        return owner, deadline, mitigation, changed

    def _write_entity_row_locked(
        self, meeting_id, entity_id, kind, status, text, confidence, structured_evidence_json,
        evidence_json, owner, deadline, mitigation, updated_at_ms, version, first_seen_seq,
        last_updated_seq,
    ):
        self._conn.execute(
            "INSERT INTO meeting_entities ("
            "meeting_id, entity_id, kind, status, text, confidence, evidence_json, "
            "evidence_segment_ids_json, owner, deadline, mitigation, updated_at_ms, "
            "version, first_seen_seq, last_updated_seq"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(meeting_id, entity_id) DO UPDATE SET "
            "kind = excluded.kind, status = excluded.status, text = excluded.text, "
            "confidence = excluded.confidence, evidence_json = excluded.evidence_json, "
            "evidence_segment_ids_json = excluded.evidence_segment_ids_json, "
            "owner = excluded.owner, deadline = excluded.deadline, mitigation = excluded.mitigation, "
            "updated_at_ms = excluded.updated_at_ms, version = excluded.version, "
            "first_seen_seq = excluded.first_seen_seq, last_updated_seq = excluded.last_updated_seq",
            (
                meeting_id,
                entity_id,
                kind,
                status,
                text,
                confidence,
                structured_evidence_json,
                evidence_json,
                owner,
                deadline,
                mitigation,
                updated_at_ms,
                version,
                first_seen_seq,
                last_updated_seq,
            ),
        )

    def create_user_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        kind: str,
        text: str,
        evidence: Any,
        now_ms: int,
        source_evidence: Sequence[Mapping[str, Any]] | None = None,
        source_message_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        entity_id = _required(entity_id, "entity_id")
        normalized_kind = str(kind or "").strip()
        event_types = {
            "decision_candidate": "meeting.decision.updated",
            "action_item": "meeting.action_item.updated",
            "risk": "meeting.risk.updated",
            "open_question": "meeting.open_question.updated",
        }
        if normalized_kind not in event_types:
            raise ValueError("unsupported meeting entity kind")
        normalized_text = " ".join(str(text or "").split())
        if not normalized_text or len(normalized_text) > 4_000:
            raise ValueError("entity text must contain 1 to 4000 characters")
        normalized_evidence = self._validate_user_entity_evidence(evidence)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            existing = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            if existing is not None:
                return self._entity_dict(existing)
            current_transcript_seq = int(
                self._conn.execute(
                    "SELECT COALESCE(MAX(transcript_seq), 0) FROM transcript_segments WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()[0]
            )
            stored_evidence, document_sources = self._verify_entity_sources_locked(
                source_evidence, source_message_id, meeting_id, normalized_evidence,
            )
            row = self._record_user_entity_locked(
                meeting_id, normalized_kind, entity_id, normalized_text, normalized_evidence,
                stored_evidence, document_sources, now_ms, current_transcript_seq, event_types,
            )
        return self._entity_dict(row)

    def _validate_user_entity_evidence(self, evidence):
        if evidence is None:
            evidence = []
        if not isinstance(evidence, list) or len(evidence) > 64:
            raise ValueError("entity evidence must contain at most 64 items")
        normalized_evidence: list[dict[str, Any]] = []
        for index, item in enumerate(evidence):
            if not isinstance(item, Mapping):
                raise ValueError(f"evidence[{index}] must be an object")
            segment_id = _required(str(item.get("segment_id") or ""), f"evidence[{index}].segment_id")
            quote = _required(str(item.get("quote") or ""), f"evidence[{index}].quote")
            normalized_evidence.append(
                {
                    "segment_id": segment_id,
                    "transcript_seq": item.get("transcript_seq"),
                    "start_ms": item.get("start_ms"),
                    "end_ms": item.get("end_ms"),
                    "quote": quote[:4_000],
                }
            )
        return normalized_evidence

    def _verify_entity_sources_locked(
        self, source_evidence, source_message_id, meeting_id, normalized_evidence,
    ):
        document_sources = list(source_evidence or [])
        verified_source_message_id = None
        if source_message_id:
            source_message = self._conn.execute(
                "SELECT * FROM ask_messages WHERE message_id=? AND meeting_id=? AND role='assistant' AND status='completed'",
                (source_message_id, meeting_id),
            ).fetchone()
            if source_message is not None:
                verified_source_message_id = source_message["message_id"]
                document_sources = [item for item in json.loads(source_message["evidence_json"] or "[]") if item.get("source_type") in {"document", "meeting_attachment", "project_state"}]
        if len(document_sources) > 6 or any(not isinstance(item, Mapping) or item.get("source_type") not in {"document", "meeting_attachment", "project_state"} for item in document_sources):
            raise ValueError("entity sources must contain at most 6 typed document references")
        if document_sources and source_evidence_state(self._conn, meeting_id, document_sources) != "valid":
            raise ValueError("资料来源已经变化，请重新核对后保存")
        stored_evidence = ({"source_evidence": document_sources, "transcript_evidence": normalized_evidence,
                            "source_message_id": verified_source_message_id}
                           if document_sources else normalized_evidence[-1] if normalized_evidence else {})
        return stored_evidence, document_sources

    def _record_user_entity_locked(
        self, meeting_id, normalized_kind, entity_id, normalized_text, normalized_evidence,
        stored_evidence, document_sources, now_ms, current_transcript_seq, event_types,
    ):
        entity = self._upsert_entity_locked(
            meeting_id,
            normalized_kind,
            {
                "id": entity_id,
                "status": "candidate" if normalized_kind != "open_question" else "open",
                "text": normalized_text,
                "confidence": 1.0,
                "evidence_segment_ids": [item["segment_id"] for item in normalized_evidence],
                "evidence": stored_evidence,
                "evidence_items": [stored_evidence] if document_sources else normalized_evidence,
                "owner": None,
                "deadline": None,
                "mitigation": None,
                "updated_at_ms": now_ms,
            },
            current_transcript_seq=current_transcript_seq,
        )
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type=event_types[normalized_kind],
            aggregate_type="meeting_entity",
            aggregate_id=entity_id,
            occurred_at_ms=now_ms,
            idempotency_key=f"meeting.entity.user_create:{entity_id}",
            payload={"entity": entity, "operation": "user_create", "source": "user"},
            correlation_id=meeting_id,
            causation_id=entity_id,
        )
        row = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, entity_id),
        ).fetchone()
        return row
