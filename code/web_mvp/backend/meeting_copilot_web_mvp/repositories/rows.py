from __future__ import annotations

import json
import sqlite3
from typing import Any, Mapping

from ..discussion_state_diagnostics import sanitize_state_failure_output
from ..knowledge_context import source_evidence_state
from .intelligence_context import _intelligence_timing_envelope
from .note_creation import is_standalone_note
from .validation import _public_job_error_class


class RowConversionMixin:
    def _entity_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        entity = {
            "id": row["entity_id"],
            "text": row["text"],
            "status": row["status"],
            "evidence_segment_ids": json.loads(row["evidence_segment_ids_json"]),
            "updated_at_ms": row["updated_at_ms"],
            "version": int(row["version"]),
            "first_seen_seq": int(row["first_seen_seq"]),
            "last_updated_seq": int(row["last_updated_seq"]),
        }
        kind = str(row["kind"])
        entity.update(
            {
                "confidence": float(row["confidence"] or 0.0),
                "evidence": json.loads(row["evidence_json"] or "{}"),
            }
        )
        structured_evidence = entity["evidence"]
        document_sources = structured_evidence.get("source_evidence", []) if isinstance(structured_evidence, Mapping) else []
        if document_sources:
            with self._lock:
                state = source_evidence_state(self._conn, row["meeting_id"], document_sources)
            entity.update(source_evidence=document_sources, evidence_status=state)
            entity["source_message_id"] = structured_evidence.get("source_message_id")
            if state == "stale" and entity["status"] not in {"dismissed", "cancelled", "done", "closed", "ignored"}:
                entity["status"] = "needs_review"
        if kind == "action_item":
            entity.update({"owner": row["owner"], "deadline": row["deadline"]})
        if kind == "risk":
            entity["mitigation"] = row["mitigation"]
        return entity

    @staticmethod
    def _agent_work_item_dict(row: sqlite3.Row, evidence_rows: list[sqlite3.Row] | None = None) -> dict[str, Any]:
        """Decode the durable PI work-item projection without model internals."""

        evidence = json.loads(row["evidence_json"] or "[]")
        evidence_ids = json.loads(row["evidence_segment_ids_json"] or "[]")
        needed = json.loads(row["needed_json"] or "[]")
        item = {
            "work_item_id": row["work_item_id"],
            "meeting_id": row["meeting_id"],
            "dedupe_key": row["dedupe_key"],
            "kind": row["kind"],
            "state": row["state"],
            "priority": int(row["priority"]),
            "title": row["title"],
            "summary": row["summary"],
            "trigger_type": row["trigger_type"],
            "trigger_job_id": row["trigger_job_id"],
            "latest_decision_id": row["latest_decision_id"],
            "latest_run_id": row["latest_run_id"],
            "evidence": evidence if isinstance(evidence, list) else [],
            "evidence_segment_ids": evidence_ids if isinstance(evidence_ids, list) else [],
            "needed": needed if isinstance(needed, list) else [],
            "last_checked_seq": row["last_checked_seq"],
            "next_check_at_ms": row["next_check_at_ms"],
            "last_execution_status": row["last_execution_status"],
            "failure_reason": row["failure_reason"],
            "version": int(row["version"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "resolved_at_ms": row["resolved_at_ms"],
            "context": json.loads(row["context_json"] or "{}"),
            "input_context": json.loads(row["input_context_json"] or "{}"),
        }
        if evidence_rows is not None:
            item["evidence_links"] = [
                {
                    "segment_id": evidence_row["segment_id"],
                    "revision": int(evidence_row["revision"]),
                    "relation": evidence_row["relation"],
                    "quote": evidence_row["quote"],
                    "observed_at_ms": int(evidence_row["observed_at_ms"]),
                }
                for evidence_row in evidence_rows
            ]
        return item

    @staticmethod
    def _meeting_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "state": row["state"],
            "title": row["title"],
            "title_source": row["title_source"],
            "started_at_ms": row["started_at_ms"],
            "ended_at_ms": row["ended_at_ms"],
            "latest_seq": int(row["latest_seq"]),
            "revision": int(row["revision"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _speaker_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "speaker_id": row["speaker_id"],
            "speaker_label": row["speaker_label"],
            "label_source": row["label_source"],
            "label_locked": bool(row["label_locked"]),
            "ordinal": int(row["ordinal"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _speaker_run_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "run_id": row["run_id"],
            "source": row["source"],
            "model": row["model"],
            "status": row["status"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _speaker_turn_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "run_id": row["run_id"],
            "turn_id": row["turn_id"],
            "start_ms": int(row["start_ms"]),
            "end_ms": int(row["end_ms"]),
            "cluster_label": row["cluster_label"],
            "speaker_id": row["speaker_id"],
            "confidence": row["confidence"],
            "is_stable": bool(row["is_stable"]),
            "window_ids": json.loads(row["window_ids_json"] or "[]"),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _speaker_attribution_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "segment_id": row["segment_id"],
            "attribution_revision": int(row["attribution_revision"]),
            "run_id": row["run_id"],
            "speaker_id": row["speaker_id"],
            "confidence": row["confidence"],
            "source": row["source"],
            "reason": row["reason"],
            "created_at_ms": int(row["created_at_ms"]),
        }

    @staticmethod
    def _semantic_paragraph_dict(
        row: sqlite3.Row,
        *,
        checkpoint_ids: list[str],
    ) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "paragraph_id": row["paragraph_id"],
            "revision": int(row["revision"]),
            "text": row["text"],
            "start_ms": row["start_ms"],
            "end_ms": row["end_ms"],
            "speaker_id": row["speaker_id"],
            "speaker_label": row["speaker_label"],
            "speaker_confidence": row["speaker_confidence"],
            "status": row["status"],
            "projection_version": int(row["projection_version"]),
            "checkpoint_ids": list(checkpoint_ids),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _segment_dict(row: sqlite3.Row) -> dict[str, Any]:
        segment = {
            "meeting_id": row["meeting_id"],
            "segment_id": row["segment_id"],
            "final_id": row["final_id"],
            "transcript_seq": int(row["transcript_seq"]),
            "text": row["text"],
            "normalized_text": row["normalized_text"],
            "started_at_ms": row["started_at_ms"],
            "ended_at_ms": row["ended_at_ms"],
            "source_track": row["source_track"],
            "duplicate_of_segment_id": row["duplicate_of_segment_id"],
            "source_duplicate_similarity": row["source_duplicate_similarity"],
            "speaker_id": row["speaker_id"],
            "speaker_label": row["speaker_label"],
            "speaker_confidence": row["speaker_confidence"],
            "speaker_attribution_revision": int(row["speaker_attribution_revision"] or 0),
            "speaker_attribution_source": row["speaker_attribution_source"],
            "speaker_attribution_reason": row["speaker_attribution_reason"],
            "revision": int(row["revision"]),
            "evidence_hash": row["evidence_hash"],
            "correction_status": row["correction_status"] or "pending",
            "correction_before_text": row["correction_before_text"],
            "correction_after_text": row["correction_after_text"],
            "correction_error_class": row["correction_error_class"],
            "correction_updated_at_ms": row["correction_updated_at_ms"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }
        if row["recovery_job_id"]:
            segment["recovery_job_id"] = row["recovery_job_id"]
            segment["recovery_provenance"] = json.loads(row["recovery_provenance_json"])
        return segment

    @staticmethod
    def _event_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "seq": int(row["seq"]),
            "event_id": row["event_id"],
            "type": row["type"],
            "aggregate_type": row["aggregate_type"],
            "aggregate_id": row["aggregate_id"],
            "occurred_at_ms": int(row["occurred_at_ms"]),
            "correlation_id": row["correlation_id"],
            "causation_id": row["causation_id"],
            "idempotency_key": row["idempotency_key"],
            "payload": json.loads(row["payload_json"]),
            "published_at_ms": row["published_at_ms"],
        }

    @staticmethod
    def _job_dict(row: sqlite3.Row) -> dict[str, Any]:
        job = {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "kind": row["kind"],
            "status": row["status"],
            "priority": int(row["priority"]),
            "input_transcript_seq": int(row["input_transcript_seq"]),
            "input_version": int(row["input_version"]),
            "evidence_segment_id": row["evidence_segment_id"],
            "evidence_hash": row["evidence_hash"],
            "generation_id": row["generation_id"],
            "trigger_type": row["trigger_type"],
            "work_item_id": row["work_item_id"],
            "trigger_reference_seq": row["trigger_reference_seq"],
            "user_request": row["user_request"],
            "request_context": json.loads(row["request_context_json"] or "{}"),
            "idempotency_key": row["idempotency_key"],
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "next_attempt_at_ms": int(row["next_attempt_at_ms"]),
            "deadline_at_ms": row["deadline_at_ms"],
            "output": json.loads(row["output_json"]) if row["output_json"] is not None else None,
            "error_class": row["error_class"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }
        if str(job["kind"]) == "intelligence":
            job.update(
                {
                    "job_created_at_ms": job["created_at_ms"],
                    "final_committed_at_ms": row["final_committed_at_ms"],
                    "job_started_at_ms": row["job_started_at_ms"],
                    "decision_completed_at_ms": row["decision_completed_at_ms"],
                    "projected_at_ms": row["projected_at_ms"],
                }
            )
            job["timing"] = _intelligence_timing_envelope(job)
        return job

    @staticmethod
    def _job_status_summary(job: dict[str, Any]) -> dict[str, Any]:
        summary = {
            "id": job["id"],
            "kind": job["kind"],
            "status": job["status"],
            "attempts": job["attempts"],
            "max_attempts": job["max_attempts"],
            "error_class": _public_job_error_class(job["error_class"]),
            "created_at_ms": job["created_at_ms"],
            "updated_at_ms": job["updated_at_ms"],
            "completed_at_ms": job["completed_at_ms"],
        }
        if job.get("error_class") == "post_meeting_source_ineligible":
            summary["retryable"] = False
        if str(job.get("kind") or "") == "intelligence":
            summary.update(
                {
                    "evidence_segment_id": job.get("evidence_segment_id"),
                    "deadline_at_ms": job.get("deadline_at_ms"),
                    "job_created_at_ms": job.get("job_created_at_ms", job.get("created_at_ms")),
                    "final_committed_at_ms": job.get("final_committed_at_ms"),
                    "job_started_at_ms": job.get("job_started_at_ms"),
                    "decision_completed_at_ms": job.get("decision_completed_at_ms"),
                    "projected_at_ms": job.get("projected_at_ms"),
                    "timing": job.get("timing"),
                    "trigger_type": job.get("trigger_type"),
                    "work_item_id": job.get("work_item_id"),
                    "user_request": str(job.get("user_request") or "")[:300] or None,
                    "request_context": {key: (job.get("request_context") or {})[key] for key in
                        ("profile", "intent", "topic_id", "analysis_basis_revision", "task_mode") if key in (job.get("request_context") or {})},
                }
            )
            if job.get("status") == "failed" and (job.get("request_context") or {}).get("task_mode") == "discussion_state":
                failure_output = sanitize_state_failure_output(job.get("output"))
                if failure_output is not None:
                    summary.update(failure_diagnostics=failure_output["failure_diagnostics"],
                                   provider_attempt_count=failure_output["provider_attempt_count"], usage=failure_output["usage"])
        return summary

    def _ask_message_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        evidence = json.loads(row["evidence_json"] or "[]")
        with self._lock:
            evidence_status = source_evidence_state(self._conn, row["meeting_id"], evidence)
            from ..user_memory import input_context_state
            if input_context_state(self._conn, row["meeting_id"], json.loads(row["input_context_json"] or "{}")) == "stale":
                evidence_status = "stale"
        return {
            "message_id": row["message_id"],
            "thread_id": row["thread_id"],
            "meeting_id": row["meeting_id"],
            "role": row["role"],
            "content": row["content"],
            "scope": row["scope"],
            "evidence": evidence,
            "evidence_status": evidence_status,
            "status": row["status"],
            "error_class": row["error_class"],
            "pinned_kind": row["pinned_kind"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def _note_dict(
        self,
        row: sqlite3.Row,
        *,
        evidence_rows: list[sqlite3.Row],
    ) -> dict[str, Any]:
        document_sources: list[dict[str, Any]] = []
        state = "unknown"
        if row["source_kind"] == "ask_ai" and row["source_message_id"]:
            with self._lock:
                source = self._conn.execute("SELECT evidence_json FROM ask_messages WHERE message_id=? AND meeting_id=?", (row["source_message_id"], row["meeting_id"])).fetchone()
                if source is not None:
                    original_sources = json.loads(source["evidence_json"] or "[]")
                    document_sources = [item for item in original_sources if item.get("source_type") in {"document", "meeting_attachment", "project_state"}]
                    state = source_evidence_state(self._conn, row["meeting_id"], original_sources)
        return {
            "note_id": row["note_id"],
            **({"standalone": True} if is_standalone_note(row["note_id"]) else {}),
            "meeting_id": row["meeting_id"],
            "title": row["title"],
            "body": row["body"],
            "source_kind": row["source_kind"],
            "source_message_id": row["source_message_id"],
            "source_evidence": document_sources,
            "evidence_status": state,
            "version": int(row["version"]),
            "status": row["status"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "evidence": [
                {
                    "ordinal": int(evidence_row["ordinal"]),
                    "meeting_id": evidence_row["source_meeting_id"],
                    "segment_id": evidence_row["segment_id"],
                    "transcript_seq": evidence_row["transcript_seq"],
                    "start_ms": evidence_row["start_ms"],
                    "end_ms": evidence_row["end_ms"],
                    "quote": evidence_row["quote"],
                }
                for evidence_row in evidence_rows
            ],
        }

    @staticmethod
    def _suggestion_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "suggestion_id": row["suggestion_id"],
            "meeting_id": row["meeting_id"],
            "job_id": row["job_id"],
            "generation_id": row["generation_id"],
            "kind": row["kind"],
            "question_text": row["question_text"],
            "evidence_segment_id": row["evidence_segment_id"],
            "evidence_transcript_seq": int(row["evidence_transcript_seq"]),
            "evidence_hash": row["evidence_hash"],
            "state_revision": int(row["state_revision"]),
            "context_evidence": json.loads(row["context_evidence_json"] or "[]"),
            "source_evidence": json.loads(row["source_evidence_json"] or "[]"),
            "input_context": json.loads(row["input_context_json"] or "{}"),
            "supersedes_suggestion_id": row["supersedes_suggestion_id"],
            "status": row["status"],
            "draft_text": row["draft_text"],
            "draft_seq": int(row["draft_seq"]),
            "text": row["text"],
            "final_draft_seq": row["final_draft_seq"],
            "runtime": row["runtime"],
            "provider": row["provider"],
            "model": row["model"],
            "ttft_ms": row["ttft_ms"],
            "completed_ms": row["completed_ms"],
            "error_class": row["error_class"],
            "feedback": row["feedback"],
            "feedback_at_ms": row["feedback_at_ms"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "committed_at_ms": row["committed_at_ms"],
        }
