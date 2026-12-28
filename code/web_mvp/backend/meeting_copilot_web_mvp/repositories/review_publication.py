from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Mapping, Sequence

from .errors import IntelligenceDeadlineExceeded, JobLeaseLostError, ReviewSourceChangedError
from .projection_utils import _json_dump
from .validation import _required


class ReviewPublicationMixin:

    def _review_publication_time_locked(
        self,
        *,
        meeting_id: str,
        job_id: str,
        kind: str,
        claim: Mapping[str, Any] | None,
        now_ms: int,
        expected_transcript_hash: str | None,
        expected_transcript_revision: int | None,
    ) -> int:
        # Direct historical/manual persistence remains compatible. Durable
        # handlers must pass the exact claim returned by claim_next_job.
        if claim is None:
            return now_ms
        clock = self._projection_clock_ms or (lambda: time.time_ns() // 1_000_000)
        now_ms = max(now_ms, int(clock()))
        self._raise_if_tombstoned_locked(meeting_id)
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if (
            row is None or claim.get("id") != job_id
            or claim.get("meeting_id") != meeting_id or row["meeting_id"] != meeting_id
            or claim.get("kind") != kind or row["kind"] != kind
            or claim.get("status") != "running" or row["status"] != "running"
            or not claim.get("lease_owner") or row["lease_owner"] != claim.get("lease_owner")
            or type(claim.get("attempts")) is not int or row["attempts"] != claim["attempts"]
            or type(claim.get("lease_until_ms")) is not int
            or int(row["lease_until_ms"] or 0) < claim["lease_until_ms"]
            or int(row["lease_until_ms"] or 0) <= now_ms
            or claim.get("deadline_at_ms") != row["deadline_at_ms"]
        ):
            raise JobLeaseLostError("post-meeting publication lost its durable claim")
        if row["deadline_at_ms"] is not None and now_ms >= int(row["deadline_at_ms"]):
            raise IntelligenceDeadlineExceeded("post-meeting publication exceeded its deadline")
        source = self._canonical_transcript_state_locked(meeting_id)
        if (
            expected_transcript_hash is None or source["hash"] != expected_transcript_hash
            or (expected_transcript_revision is not None and source["revision"] != expected_transcript_revision)
        ):
            raise ReviewSourceChangedError("review source changed during generation")
        return now_ms

    def publish_direct_review(self, meeting_id: str, expected_hash: str, **fields: Any) -> None:
        """Guard a user-triggered legacy write in the same SQLite transaction."""
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._canonical_transcript_state_locked(meeting_id)["hash"] != expected_hash:
                raise ReviewSourceChangedError("review source changed during generation")
            self._save_legacy_review_fields_locked(meeting_id, **fields)

    def _save_legacy_review_fields_locked(
        self, meeting_id: str, *, minutes: Mapping[str, Any] | None = None,
        approach_cards: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        # Both repositories use this database. Updating the latest row here
        # keeps the legacy projection in the same guarded publication transaction.
        row = self._conn.execute(
            "SELECT record_json FROM asr_live_sessions WHERE session_id = ?", (meeting_id,),
        ).fetchone()
        if row is None:
            raise ReviewSourceChangedError("review source record is no longer available")
        record = json.loads(row["record_json"])
        if minutes is not None:
            record["minutes"] = dict(minutes)
        if approach_cards:
            merged = {str(card.get("card_id")): dict(card) for card in record.get("approach_cards") or []}
            merged.update({str(card.get("card_id")): dict(card) for card in approach_cards})
            record["approach_cards"] = list(merged.values())
        stored_minutes = record.get("minutes") or {}
        self._conn.execute(
            "UPDATE asr_live_sessions SET record_json = ?, has_minutes = ? WHERE session_id = ?",
            (_json_dump(record), int(bool(stored_minutes.get("minutes_md") or stored_minutes.get("minutes_json"))), meeting_id),
        )

    def save_minutes(
        self,
        *,
        meeting_id: str,
        job_id: str,
        markdown: str,
        structured: Mapping[str, Any] | None,
        degraded: bool,
        now_ms: int,
        expected_transcript_hash: str | None = None,
        expected_transcript_revision: int | None = None,
        expected_claim: Mapping[str, Any] | None = None,
        legacy_minutes: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        markdown = _required(markdown, "markdown")
        now_ms = max(0, int(now_ms))
        structured_payload = dict(structured) if structured is not None else {}
        with self._write_transaction():
            now_ms = self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="minutes", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
            if expected_transcript_hash is not None and self._canonical_transcript_state_locked(meeting_id)["hash"] != expected_transcript_hash:
                raise ReviewSourceChangedError("review source changed during generation")
            version = self._write_minutes_version_locked(meeting_id, now_ms, job_id, markdown, degraded, structured)
            self._publish_minutes_and_decisions_locked(
                meeting_id, markdown, structured, degraded, job_id, now_ms, structured_payload,
            )
            self._publish_minutes_actions_and_risks_locked(meeting_id, structured_payload, job_id, now_ms)
            artifact = self._minutes_locked(meeting_id)
            if legacy_minutes is not None:
                if expected_claim is None:
                    raise ValueError("legacy minutes publication requires a durable claim")
                self._save_legacy_review_fields_locked(meeting_id, minutes=dict(legacy_minutes))
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.minutes.ready",
                aggregate_type="minutes",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.minutes:{job_id}:{version}",
                payload=artifact,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
            self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="minutes", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
        return artifact

    def _write_minutes_version_locked(self, meeting_id, now_ms, job_id, markdown, degraded, structured):
        existing = self._conn.execute(
            "SELECT version, created_at_ms FROM minutes WHERE meeting_id = ?",
            (meeting_id,),
        ).fetchone()
        version = int(existing["version"]) + 1 if existing is not None else 1
        created_at_ms = int(existing["created_at_ms"]) if existing is not None else now_ms
        self._conn.execute(
            "INSERT INTO minutes (meeting_id, job_id, version, status, markdown, "
            "structured_json, created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(meeting_id) DO UPDATE SET job_id = excluded.job_id, "
            "version = excluded.version, status = excluded.status, markdown = excluded.markdown, "
            "structured_json = excluded.structured_json, updated_at_ms = excluded.updated_at_ms",
            (
                meeting_id,
                job_id,
                version,
                "degraded" if degraded else "ready",
                markdown,
                _json_dump(structured) if structured is not None else None,
                created_at_ms,
                now_ms,
            ),
        )
        return version

    def _publish_minutes_and_decisions_locked(
        self, meeting_id, markdown, structured, degraded, job_id, now_ms, structured_payload,
    ):
        self._save_ai_generated_document_locked(
            meeting_id=meeting_id,
            document_kind="minutes",
            content={
                "markdown": markdown,
                "structured": dict(structured) if structured is not None else None,
                "status": "degraded" if degraded else "ready",
            },
            author=f"ai:{job_id}",
            now_ms=now_ms,
        )
        self._save_ai_generated_document_locked(
            meeting_id=meeting_id,
            document_kind="decisions",
            content={
                "decisions": [
                    {
                        "id": f"decision-ai-{index}",
                        "text": str(value).strip(),
                        "status": "confirmed",
                        "evidence_segment_id": None,
                    }
                    for index, value in enumerate(structured_payload.get("decisions") or [])
                    if str(value).strip()
                ],
            },
            author=f"ai:{job_id}:decisions",
            now_ms=now_ms,
        )

    def _publish_minutes_actions_and_risks_locked(self, meeting_id, structured_payload, job_id, now_ms):
        self._save_ai_generated_document_locked(
            meeting_id=meeting_id,
            document_kind="action_items",
            content={
                "action_items": [
                    {
                        "id": f"action-ai-{index}",
                        "text": str(item.get("item") or item.get("text") or "").strip(),
                        "status": "open",
                        "evidence_segment_id": None,
                        "owner": item.get("owner"),
                        "deadline": item.get("deadline"),
                    }
                    for index, item in enumerate(structured_payload.get("action_items") or [])
                    if isinstance(item, Mapping) and str(item.get("item") or item.get("text") or "").strip()
                ],
            },
            author=f"ai:{job_id}:action_items",
            now_ms=now_ms,
        )
        self._save_ai_generated_document_locked(
            meeting_id=meeting_id,
            document_kind="risks",
            content={
                "risks": [
                    {
                        "id": f"risk-ai-{index}",
                        "text": str(value).strip(),
                        "status": "open",
                        "evidence_segment_id": None,
                        "mitigation": None,
                    }
                    for index, value in enumerate(structured_payload.get("risks") or [])
                    if str(value).strip()
                ],
            },
            author=f"ai:{job_id}:risks",
            now_ms=now_ms,
        )

    def save_approach_cards(
        self,
        *,
        meeting_id: str,
        job_id: str,
        cards: list[Mapping[str, Any]],
        degraded: bool,
        now_ms: int,
        expected_transcript_hash: str | None = None,
        expected_transcript_revision: int | None = None,
        expected_claim: Mapping[str, Any] | None = None,
        legacy_cards: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            now_ms = self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="approach", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
            if expected_transcript_hash is not None and self._canonical_transcript_state_locked(meeting_id)["hash"] != expected_transcript_hash:
                raise ReviewSourceChangedError("review source changed during generation")
            artifact = self._write_approach_artifact_locked(meeting_id, now_ms, job_id, degraded, cards)
            if legacy_cards is not None:
                if expected_claim is None:
                    raise ValueError("legacy approach publication requires a durable claim")
                self._save_legacy_review_fields_locked(meeting_id, approach_cards=legacy_cards)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.approach.ready",
                aggregate_type="approach",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.approach:{job_id}",
                payload=artifact,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
            self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="approach", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
        return artifact

    def _write_approach_artifact_locked(self, meeting_id, now_ms, job_id, degraded, cards):
        existing = self._conn.execute(
            "SELECT created_at_ms FROM approach_artifacts WHERE meeting_id = ?",
            (meeting_id,),
        ).fetchone()
        created_at_ms = int(existing["created_at_ms"]) if existing is not None else now_ms
        self._conn.execute(
            "INSERT INTO approach_artifacts (meeting_id, job_id, cards_json, degraded, "
            "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(meeting_id) DO UPDATE SET job_id = excluded.job_id, "
            "cards_json = excluded.cards_json, degraded = excluded.degraded, "
            "updated_at_ms = excluded.updated_at_ms",
            (
                meeting_id,
                job_id,
                _json_dump([dict(card) for card in cards]),
                int(bool(degraded)),
                created_at_ms,
                now_ms,
            ),
        )
        artifact = {
            "meeting_id": meeting_id,
            "job_id": job_id,
            "cards": [dict(card) for card in cards],
            "degraded": bool(degraded),
            "updated_at_ms": now_ms,
        }
        return artifact

    def rebuild_search_document(
        self,
        *,
        meeting_id: str,
        job_id: str,
        now_ms: int,
        expected_claim: Mapping[str, Any] | None = None,
        expected_transcript_hash: str | None = None,
        expected_transcript_revision: int | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            now_ms = self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="index", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
            artifact, transcript_hash = self._write_transcript_search_document_locked(meeting_id, now_ms, job_id)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.index.ready",
                aggregate_type="search_document",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.index:{job_id}:{transcript_hash}",
                payload=artifact,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
            self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="index", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
        return artifact

    def _write_transcript_search_document_locked(self, meeting_id, now_ms, job_id):
        rows = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq",
            (meeting_id,),
        ).fetchall()
        source = self._canonical_transcript_state_locked(meeting_id)
        transcript_text = "\n".join(item["text"] for item in source["segments"])
        transcript_hash = hashlib.sha256(transcript_text.encode("utf-8")).hexdigest()
        self._conn.execute(
            "INSERT INTO search_documents (meeting_id, transcript_text, transcript_hash, updated_at_ms) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(meeting_id) DO UPDATE SET "
            "transcript_text = excluded.transcript_text, transcript_hash = excluded.transcript_hash, "
            "updated_at_ms = excluded.updated_at_ms",
            (meeting_id, transcript_text, transcript_hash, now_ms),
        )
        self._save_ai_generated_document_locked(
            meeting_id=meeting_id,
            document_kind="transcript",
            content={
                "segments": [
                    {
                        "segment_id": row["segment_id"],
                        "text": row["normalized_text"],
                        "started_at_ms": row["started_at_ms"],
                        "ended_at_ms": row["ended_at_ms"],
                    }
                    for row in rows
                ],
            },
            author=f"ai:{job_id}",
            now_ms=now_ms,
        )
        artifact = {
            "meeting_id": meeting_id,
            "job_id": job_id,
            "transcript_hash": transcript_hash,
            "character_count": len(transcript_text),
            "updated_at_ms": now_ms,
        }
        return artifact, transcript_hash

    def _minutes_locked(self, meeting_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM minutes WHERE meeting_id = ?",
            (meeting_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "meeting_id": row["meeting_id"],
            "job_id": row["job_id"],
            "version": int(row["version"]),
            "status": row["status"],
            "markdown": row["markdown"],
            "structured": json.loads(row["structured_json"]) if row["structured_json"] is not None else None,
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }
