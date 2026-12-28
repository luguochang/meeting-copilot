from __future__ import annotations

import json
from typing import Any, Mapping

from .projection_utils import _json_dump
from .validation import _required


class EntityChangeMixin:
    def set_entity_status(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        status: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a human confirmation or dismissal without changing evidence."""

        meeting_id = _required(meeting_id, "meeting_id")
        entity_id = _required(entity_id, "entity_id")
        status = _required(status, "status")
        if status not in {"candidate", "confirmed", "dismissed"}:
            raise ValueError("entity status must be candidate, confirmed, or dismissed")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"meeting entity not found: {entity_id}")
            if str(row["status"]) == status:
                return self._entity_dict(row)
            self._conn.execute(
                "UPDATE meeting_entities SET status = ?, version = version + 1, updated_at_ms = ? "
                "WHERE meeting_id = ? AND entity_id = ?",
                (status, now_ms, meeting_id, entity_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            event_type = {
                "current_topic": "meeting.topic.updated",
                "open_question": "meeting.open_question.updated",
                "decision_candidate": "meeting.decision.updated",
                "action_item": "meeting.action_item.updated",
                "risk": "meeting.risk.updated",
            }[str(updated["kind"])]
            entity = self._entity_dict(updated)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type=event_type,
                aggregate_type="meeting_entity",
                aggregate_id=entity_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.entity.status:{entity_id}:{int(updated['version'])}",
                payload={"entity": entity, "status": status},
                correlation_id=correlation_id or meeting_id,
                causation_id=entity_id,
            )
            from ..source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "meeting_entity", entity_id, now_ms, source_meeting_id=meeting_id)
            return entity

    def update_entity_fields(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        fields: Mapping[str, Any],
        expected_version: int | None,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        entity_id = _required(entity_id, "entity_id")
        allowed_fields = {"text", "owner", "deadline", "mitigation"}
        unsupported = set(fields) - allowed_fields
        if unsupported:
            raise ValueError(f"unsupported entity fields: {', '.join(sorted(unsupported))}")
        if not fields:
            raise ValueError("entity update requires at least one editable field")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"meeting entity not found: {entity_id}")
            if expected_version is not None and int(row["version"]) != int(expected_version):
                raise RuntimeError("meeting entity version conflict")
            values, changed = self._edited_entity_values(row, allowed_fields, fields)
            if not changed:
                return self._entity_dict(row)
            self._conn.execute(
                "UPDATE meeting_entities SET text = ?, owner = ?, deadline = ?, mitigation = ?, "
                "version = version + 1, updated_at_ms = ? WHERE meeting_id = ? AND entity_id = ?",
                (
                    values["text"],
                    values["owner"],
                    values["deadline"],
                    values["mitigation"],
                    now_ms,
                    meeting_id,
                    entity_id,
                ),
            )
            return self._record_entity_edit_locked(meeting_id, entity_id, now_ms, correlation_id)

    def _edited_entity_values(self, row, allowed_fields, fields):
        values = {
            "text": str(row["text"]),
            "owner": row["owner"],
            "deadline": row["deadline"],
            "mitigation": row["mitigation"],
        }
        for field in allowed_fields.intersection(fields):
            value = fields[field]
            if field == "text":
                normalized = " ".join(str(value or "").split())
                if not normalized or len(normalized) > 4_000:
                    raise ValueError("entity text must contain 1 to 4000 characters")
                values[field] = normalized
            else:
                normalized = " ".join(str(value or "").split()) or None
                if normalized is not None and len(normalized) > 500:
                    raise ValueError(f"entity {field} must not exceed 500 characters")
                values[field] = normalized
        changed = any(values[field] != row[field] for field in allowed_fields)
        return values, changed

    def _record_entity_edit_locked(self, meeting_id, entity_id, now_ms, correlation_id):
        updated = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, entity_id),
        ).fetchone()
        entity = self._entity_dict(updated)
        event_type = {
            "current_topic": "meeting.topic.updated",
            "open_question": "meeting.open_question.updated",
            "decision_candidate": "meeting.decision.updated",
            "action_item": "meeting.action_item.updated",
            "risk": "meeting.risk.updated",
        }[str(updated["kind"])]
        event_seq = self._append_event_locked(
            meeting_id=meeting_id,
            event_type=event_type,
            aggregate_type="meeting_entity",
            aggregate_id=entity_id,
            occurred_at_ms=now_ms,
            idempotency_key=f"meeting.entity.user_edit:{entity_id}:{int(updated['version'])}",
            payload={"entity": entity, "operation": "user_edit", "source": "user"},
            correlation_id=correlation_id or meeting_id,
            causation_id=entity_id,
        )
        from ..source_library_provenance import invalidate_bound_sources

        invalidate_bound_sources(self._conn, "meeting_entity", entity_id, now_ms, source_meeting_id=meeting_id)
        self._conn.execute(
            "UPDATE meeting_entities SET last_updated_seq = ? WHERE meeting_id = ? AND entity_id = ?",
            (event_seq, meeting_id, entity_id),
        )
        updated = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, entity_id),
        ).fetchone()
        return self._entity_dict(updated)

    def merge_entities(
        self,
        *,
        meeting_id: str,
        target_entity_id: str,
        source_entity_id: str,
        expected_target_version: int | None,
        expected_source_version: int | None,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        target_entity_id = _required(target_entity_id, "target_entity_id")
        source_entity_id = _required(source_entity_id, "source_entity_id")
        if target_entity_id == source_entity_id:
            raise ValueError("an entity cannot be merged into itself")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            target, source = self._load_entity_merge_pair_locked(
                meeting_id, target_entity_id, source_entity_id, expected_target_version,
                expected_source_version,
            )
            evidence_ids = list(
                dict.fromkeys(
                    [
                        *json.loads(target["evidence_segment_ids_json"]),
                        *json.loads(source["evidence_segment_ids_json"]),
                    ]
                )
            )
            self._conn.execute(
                "UPDATE meeting_entities SET evidence_segment_ids_json = ?, version = version + 1, "
                "updated_at_ms = ? WHERE meeting_id = ? AND entity_id = ?",
                (_json_dump(evidence_ids), now_ms, meeting_id, target_entity_id),
            )
            self._conn.execute(
                "UPDATE meeting_entities SET status = 'dismissed', version = version + 1, "
                "updated_at_ms = ? WHERE meeting_id = ? AND entity_id = ?",
                (now_ms, meeting_id, source_entity_id),
            )
            return self._publish_entity_merge_locked(
                meeting_id, target_entity_id, source_entity_id, now_ms, correlation_id,
            )

    def _load_entity_merge_pair_locked(
        self, meeting_id, target_entity_id, source_entity_id, expected_target_version,
        expected_source_version,
    ):
        self._raise_if_tombstoned_locked(meeting_id)
        target = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, target_entity_id),
        ).fetchone()
        source = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, source_entity_id),
        ).fetchone()
        if target is None or source is None:
            raise KeyError("meeting entity merge target or source was not found")
        if str(target["kind"]) != str(source["kind"]):
            raise ValueError("only entities of the same kind can be merged")
        if expected_target_version is not None and int(target["version"]) != int(expected_target_version):
            raise RuntimeError("meeting entity target version conflict")
        if expected_source_version is not None and int(source["version"]) != int(expected_source_version):
            raise RuntimeError("meeting entity source version conflict")
        return target, source

    def _publish_entity_merge_locked(
        self, meeting_id, target_entity_id, source_entity_id, now_ms, correlation_id,
    ):
        merged_target = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, target_entity_id),
        ).fetchone()
        merged_source = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, source_entity_id),
        ).fetchone()
        event_seq = self._append_event_locked(
            meeting_id=meeting_id,
            event_type="meeting.entity.merged",
            aggregate_type="meeting_entity",
            aggregate_id=target_entity_id,
            occurred_at_ms=now_ms,
            idempotency_key=(
                f"meeting.entity.merge:{target_entity_id}:{source_entity_id}:"
                f"{int(merged_target['version'])}:{int(merged_source['version'])}"
            ),
            payload={
                "target": self._entity_dict(merged_target),
                "source": self._entity_dict(merged_source),
                "operation": "user_merge",
                "source_entity_id": source_entity_id,
                "source_type": "user",
            },
            correlation_id=correlation_id or meeting_id,
            causation_id=source_entity_id,
        )
        self._conn.execute(
            "UPDATE meeting_entities SET last_updated_seq = ? WHERE meeting_id = ? AND entity_id IN (?, ?)",
            (event_seq, meeting_id, target_entity_id, source_entity_id),
        )
        target_result = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, target_entity_id),
        ).fetchone()
        source_result = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, source_entity_id),
        ).fetchone()
        return {
            "target": self._entity_dict(target_result),
            "source": self._entity_dict(source_result),
        }

    def confirm_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.set_entity_status(
            meeting_id=meeting_id,
            entity_id=entity_id,
            status="confirmed",
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def dismiss_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.set_entity_status(
            meeting_id=meeting_id,
            entity_id=entity_id,
            status="dismissed",
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def ignore_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.dismiss_entity(
            meeting_id=meeting_id,
            entity_id=entity_id,
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def confirm_meeting_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.confirm_entity(
            meeting_id=meeting_id,
            entity_id=entity_id,
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def dismiss_meeting_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.dismiss_entity(
            meeting_id=meeting_id,
            entity_id=entity_id,
            now_ms=now_ms,
            correlation_id=correlation_id,
        )
