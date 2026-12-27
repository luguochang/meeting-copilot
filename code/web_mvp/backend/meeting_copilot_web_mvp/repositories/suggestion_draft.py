from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .errors import StaleEvidenceError
from .validation import _required


@dataclass(frozen=True, slots=True)
class _SuggestionDraft:
    suggestion_id: str
    meeting_id: str
    job_id: str | None
    generation_id: str
    evidence_segment_id: str
    evidence_transcript_seq: int
    evidence_hash: str
    state_revision: int
    draft_text: str
    draft_seq: int
    now_ms: int
    kind: str
    question: str | None
    runtime: str | None
    provider: str | None
    model: str | None
    lease_owner: str | None


class SuggestionDraftMixin:
    def upsert_suggestion_draft(
        self,
        *,
        suggestion_id: str,
        meeting_id: str,
        job_id: str | None,
        generation_id: str,
        evidence_segment_id: str,
        evidence_transcript_seq: int,
        evidence_hash: str,
        state_revision: int,
        draft_text: str,
        draft_seq: int,
        now_ms: int,
        kind: str = "follow_up",
        question_text: str | None = None,
        runtime: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        lease_owner: str | None = None,
    ) -> dict[str, Any]:
        suggestion_id = _required(suggestion_id, "suggestion_id")
        meeting_id = _required(meeting_id, "meeting_id")
        generation_id = _required(generation_id, "generation_id")
        evidence_segment_id = _required(evidence_segment_id, "evidence_segment_id")
        evidence_hash = _required(evidence_hash, "evidence_hash")
        evidence_transcript_seq = int(evidence_transcript_seq)
        state_revision = int(state_revision)
        draft_seq = int(draft_seq)
        now_ms = max(0, int(now_ms))
        normalized_kind = str(kind or "follow_up").strip().lower()
        if normalized_kind not in {"follow_up", "answer"}:
            raise ValueError("suggestion kind must be follow_up or answer")
        normalized_question = " ".join(str(question_text or "").split()) or None
        if normalized_kind == "answer" and normalized_question is None:
            raise ValueError("answer suggestion requires question_text")
        normalized_runtime = " ".join(str(runtime or "").split()) or None
        normalized_provider = " ".join(str(provider or "").split()) or None
        normalized_model = " ".join(str(model or "").split()) or None
        if evidence_transcript_seq <= 0 or state_revision <= 0 or draft_seq < 0:
            raise ValueError("suggestion versions must be positive and draft_seq non-negative")
        normalized_lease_owner = str(lease_owner or "").strip() or None
        if normalized_lease_owner is not None and not str(job_id or "").strip():
            raise ValueError("lease_owner requires job_id")
        draft = _SuggestionDraft(
            suggestion_id=suggestion_id, meeting_id=meeting_id, job_id=job_id, generation_id=generation_id,
            evidence_segment_id=evidence_segment_id, evidence_transcript_seq=evidence_transcript_seq,
            evidence_hash=evidence_hash, state_revision=state_revision, draft_text=draft_text, draft_seq=draft_seq,
            now_ms=now_ms, kind=normalized_kind, question=normalized_question, runtime=normalized_runtime,
            provider=normalized_provider, model=normalized_model, lease_owner=normalized_lease_owner,
        )
        with self._write_transaction():
            suggestion = self._persist_suggestion_draft_locked(draft)
        return suggestion

    def _check_draft_evidence_locked(self, draft):
        if draft.lease_owner is not None:
            self._assert_job_lease_locked(
                job_id=str(draft.job_id),
                lease_owner=draft.lease_owner,
                now_ms=draft.now_ms,
            )
        evidence_row = self._conn.execute(
            "SELECT transcript_seq, evidence_hash FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (draft.meeting_id, draft.evidence_segment_id),
        ).fetchone()
        if (
            evidence_row is None
            or int(evidence_row["transcript_seq"]) != draft.evidence_transcript_seq
            or str(evidence_row["evidence_hash"]) != draft.evidence_hash
        ):
            raise StaleEvidenceError("suggestion draft references a superseded transcript revision")

    def _insert_suggestion_draft_locked(self, draft):
        self._conn.execute(
            "INSERT INTO suggestions ("
            "suggestion_id, meeting_id, job_id, generation_id, kind, question_text, "
            "runtime, provider, model, evidence_segment_id, "
            "evidence_transcript_seq, evidence_hash, state_revision, status, "
            "draft_text, draft_seq, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)",
            (
                draft.suggestion_id,
                draft.meeting_id,
                draft.job_id,
                draft.generation_id,
                draft.kind,
                draft.question,
                draft.runtime,
                draft.provider,
                draft.model,
                draft.evidence_segment_id,
                draft.evidence_transcript_seq,
                draft.evidence_hash,
                draft.state_revision,
                str(draft.draft_text),
                draft.draft_seq,
                draft.now_ms,
                draft.now_ms,
            ),
        )

    def _check_suggestion_identity_locked(self, draft, existing):
        immutable = {
            "meeting_id": draft.meeting_id,
            "job_id": draft.job_id,
            "generation_id": draft.generation_id,
            "kind": draft.kind,
            "question_text": draft.question,
            "evidence_segment_id": draft.evidence_segment_id,
            "evidence_transcript_seq": draft.evidence_transcript_seq,
            "evidence_hash": draft.evidence_hash,
            "state_revision": draft.state_revision,
        }
        conflicts = {key: (existing[key], value) for key, value in immutable.items() if existing[key] != value}
        if conflicts:
            raise ValueError(f"suggestion_id {draft.suggestion_id!r} has conflicting identity: {conflicts}")

    def _advance_suggestion_draft_locked(self, draft):
        result = self._conn.execute(
            "UPDATE suggestions SET draft_text = ?, draft_seq = ?, "
            "runtime = COALESCE(?, runtime), provider = COALESCE(?, provider), "
            "model = COALESCE(?, model), updated_at_ms = ? "
            "WHERE suggestion_id = ? AND status = 'draft' AND draft_seq < ?",
            (
                str(draft.draft_text),
                draft.draft_seq,
                draft.runtime,
                draft.provider,
                draft.model,
                draft.now_ms,
                draft.suggestion_id,
                draft.draft_seq,
            ),
        )
        return result

    def _persist_suggestion_draft_locked(self, draft):
        self._check_draft_evidence_locked(draft)
        existing = self._conn.execute(
            "SELECT * FROM suggestions WHERE suggestion_id = ?", (draft.suggestion_id,)
        ).fetchone()
        changed = False
        event_type = "suggestion.draft.started"
        if existing is None:
            self._insert_suggestion_draft_locked(draft)
            changed = True
        else:
            self._check_suggestion_identity_locked(draft, existing)
            if existing["status"] == "draft" and draft.draft_seq > int(existing["draft_seq"]):
                result = self._advance_suggestion_draft_locked(draft)
                changed = result.rowcount == 1
                event_type = "suggestion.draft.delta"
        row = self._conn.execute("SELECT * FROM suggestions WHERE suggestion_id = ?", (draft.suggestion_id,)).fetchone()
        suggestion = self._suggestion_dict(row)
        if changed:
            self._append_event_locked(
                meeting_id=draft.meeting_id,
                event_type=event_type,
                aggregate_type="suggestion",
                aggregate_id=draft.suggestion_id,
                occurred_at_ms=draft.now_ms,
                idempotency_key=f"suggestion.draft:{draft.suggestion_id}:{draft.draft_seq}",
                payload=suggestion,
                correlation_id=draft.generation_id,
                causation_id=draft.job_id,
            )
        return suggestion

    def get_suggestion(self, suggestion_id: str) -> dict[str, Any] | None:
        suggestion_id = _required(suggestion_id, "suggestion_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
        return self._suggestion_dict(row) if row is not None else None

    def update_suggestion_error(
        self,
        *,
        suggestion_id: str,
        error_class: str | None,
        now_ms: int,
        expected_job_id: str,
        expected_lease_owner: str,
    ) -> dict[str, Any]:
        """Expose transient Answer availability without terminating its draft."""

        suggestion_id = _required(suggestion_id, "suggestion_id")
        expected_job_id = _required(expected_job_id, "expected_job_id")
        expected_lease_owner = _required(expected_lease_owner, "expected_lease_owner")
        normalized_error = " ".join(str(error_class or "").split()) or None
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._assert_job_lease_locked(
                job_id=expected_job_id,
                lease_owner=expected_lease_owner,
                now_ms=now_ms,
            )
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ? AND job_id = ?",
                (suggestion_id, expected_job_id),
            ).fetchone()
            if row is None or str(row["status"]) != "draft":
                raise KeyError(f"active suggestion draft not found: {suggestion_id}")
            if row["error_class"] == normalized_error:
                return self._suggestion_dict(row)
            draft_seq = int(row["draft_seq"]) + 1
            self._conn.execute(
                "UPDATE suggestions SET error_class = ?, draft_seq = ?, updated_at_ms = ? "
                "WHERE suggestion_id = ? AND job_id = ? AND status = 'draft'",
                (
                    normalized_error,
                    draft_seq,
                    now_ms,
                    suggestion_id,
                    expected_job_id,
                ),
            )
            updated_row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
            updated = self._suggestion_dict(updated_row)
            self._append_event_locked(
                meeting_id=str(updated_row["meeting_id"]),
                event_type="suggestion.draft.delta",
                aggregate_type="suggestion",
                aggregate_id=suggestion_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"suggestion.availability:{suggestion_id}:{draft_seq}",
                payload=updated,
                correlation_id=str(updated_row["generation_id"]),
                causation_id=expected_job_id,
            )
        return updated
