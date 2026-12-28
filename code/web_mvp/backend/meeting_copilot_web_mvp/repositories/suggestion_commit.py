from __future__ import annotations

import json
from typing import Any

from ..knowledge_context import source_evidence_state
from .validation import _required


class SuggestionCommitMixin:

    def commit_suggestion(
        self,
        *,
        suggestion_id: str,
        generation_id: str,
        expected_evidence_hash: str,
        final_draft_seq: int,
        text: str,
        now_ms: int,
        runtime: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        ttft_ms: int | None = None,
        completed_ms: int | None = None,
        expected_job_id: str | None = None,
        expected_lease_owner: str | None = None,
    ) -> dict[str, Any] | None:
        suggestion_id = _required(suggestion_id, "suggestion_id")
        generation_id = _required(generation_id, "generation_id")
        expected_evidence_hash = _required(expected_evidence_hash, "expected_evidence_hash")
        text = _required(text, "text")
        final_draft_seq = int(final_draft_seq)
        now_ms = max(0, int(now_ms))
        normalized_job_id = str(expected_job_id or "").strip() or None
        normalized_lease_owner = str(expected_lease_owner or "").strip() or None
        normalized_runtime = " ".join(str(runtime or "").split()) or None
        normalized_provider = " ".join(str(provider or "").split()) or None
        normalized_model = " ".join(str(model or "").split()) or None
        normalized_ttft_ms = max(0, int(ttft_ms)) if ttft_ms is not None else None
        normalized_completed_ms = max(0, int(completed_ms)) if completed_ms is not None else None
        if (normalized_job_id is None) != (normalized_lease_owner is None):
            raise ValueError("expected_job_id and expected_lease_owner must be provided together")
        with self._write_transaction():
            if normalized_job_id is not None:
                self._assert_job_lease_locked(
                    job_id=normalized_job_id,
                    lease_owner=normalized_lease_owner,
                    now_ms=now_ms,
                )
            if not self._suggestion_sources_match_locked(suggestion_id):
                return None
            result = self._write_committed_suggestion_locked(
                text, final_draft_seq, suggestion_id, generation_id, normalized_runtime, normalized_provider,
                normalized_model, normalized_ttft_ms, normalized_completed_ms, now_ms, expected_evidence_hash,
            )
            if result.rowcount != 1:
                return None
            suggestion = self._publish_suggestion_commit_locked(suggestion_id, now_ms, final_draft_seq, generation_id)
        return suggestion

    def _suggestion_sources_match_locked(self, suggestion_id):
        context_row = self._conn.execute(
            "SELECT meeting_id, context_evidence_json,source_evidence_json,input_context_json FROM suggestions WHERE suggestion_id = ?",
            (suggestion_id,),
        ).fetchone()
        if context_row is not None:
            document_bindings = json.loads(context_row["source_evidence_json"] or "[]")
            if document_bindings and source_evidence_state(self._conn, context_row["meeting_id"], document_bindings) != "valid":
                return False
            input_binding = json.loads(context_row["input_context_json"] or "{}")
            if input_binding:
                from ..user_memory import input_context_state

                if input_context_state(self._conn, context_row["meeting_id"], input_binding) != "valid":
                    return False
            for binding in json.loads(context_row["context_evidence_json"] or "[]"):
                source = self._conn.execute(
                    "SELECT evidence_hash FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (context_row["meeting_id"], binding["segment_id"]),
                ).fetchone()
                if source is None or source["evidence_hash"] != binding["evidence_hash"]:
                    return False
        return True

    def _write_committed_suggestion_locked(
        self, text, final_draft_seq, suggestion_id, generation_id, normalized_runtime, normalized_provider,
        normalized_model, normalized_ttft_ms, normalized_completed_ms, now_ms, expected_evidence_hash,
    ):
        result = self._conn.execute(
            "UPDATE suggestions SET status = 'committed', text = ?, final_draft_seq = ?, "
            "runtime = COALESCE(?, runtime), provider = COALESCE(?, provider), "
            "model = COALESCE(?, model), ttft_ms = COALESCE(?, ttft_ms), "
            "completed_ms = COALESCE(?, completed_ms), error_class = NULL, "
            "committed_at_ms = ?, updated_at_ms = ? "
            "WHERE suggestion_id = ? AND generation_id = ? AND status = 'draft' "
            "AND evidence_hash = ? AND draft_seq = ? "
            "AND EXISTS ("
            "SELECT 1 FROM transcript_segments AS segment "
            "WHERE segment.meeting_id = suggestions.meeting_id "
            "AND segment.segment_id = suggestions.evidence_segment_id "
            "AND segment.transcript_seq = suggestions.evidence_transcript_seq "
            "AND segment.evidence_hash = suggestions.evidence_hash"
            ")",
            (
                text,
                final_draft_seq,
                normalized_runtime,
                normalized_provider,
                normalized_model,
                normalized_ttft_ms,
                normalized_completed_ms,
                now_ms,
                now_ms,
                suggestion_id,
                generation_id,
                expected_evidence_hash,
                final_draft_seq,
            ),
        )
        return result

    def _publish_suggestion_commit_locked(self, suggestion_id, now_ms, final_draft_seq, generation_id):
        row = self._conn.execute("SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,)).fetchone()
        suggestion = self._suggestion_dict(row)
        self._append_event_locked(
            meeting_id=str(row["meeting_id"]),
            event_type="suggestion.committed",
            aggregate_type="suggestion",
            aggregate_id=suggestion_id,
            occurred_at_ms=now_ms,
            idempotency_key=f"suggestion.committed:{suggestion_id}:{final_draft_seq}",
            payload=suggestion,
            correlation_id=generation_id,
            causation_id=str(row["job_id"] or "") or None,
        )
        return suggestion
