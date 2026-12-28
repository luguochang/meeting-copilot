from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from ..knowledge_context import source_evidence_state
from .errors import StaleEvidenceError
from .validation import _required


class AnswerContextEvidenceMixin:
    def bind_answer_context_evidence(
        self,
        *,
        suggestion_id: str,
        segments: Sequence[Mapping[str, Any]] | None = None,
        now_ms: int,
        expected_job_id: str,
        expected_lease_owner: str,
        supersedes_suggestion_id: str | None = None,
        source_evidence: Sequence[Mapping[str, Any]] = (),
        input_context: Mapping[str, Any] | None = None,
        memory_scene: str = "general",
    ) -> dict[str, Any]:
        """Persist every source version used by a fast answer before the call."""

        if segments is not None and (isinstance(segments, (str, bytes)) or len(segments) > 16):
            raise ValueError("answer context must contain at most 16 segments")
        if isinstance(source_evidence, (str, bytes)) or len(source_evidence) > 6 or sum(len(str(item.get("quote") or "")) for item in source_evidence) > 3_600:
            raise ValueError("answer document evidence exceeds its bounded context")
        with self._write_transaction():
            from ..user_memory import capture_input_context, input_context_state, memory_context

            self._assert_job_lease_locked(
                job_id=expected_job_id, lease_owner=expected_lease_owner, now_ms=now_ms,
            )
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,),
            ).fetchone()
            if row is None or row["kind"] != "answer" or row["status"] != "draft" or row["job_id"] != expected_job_id:
                raise StaleEvidenceError("answer draft no longer accepts context bindings")
            if source_evidence and source_evidence_state(self._conn, row["meeting_id"], source_evidence) != "valid":
                raise StaleEvidenceError("answer document source changed before binding")
            binding = dict(input_context) if input_context is not None else capture_input_context(self._conn, row["meeting_id"], memory_scene)
            if input_context_state(self._conn, row["meeting_id"], binding) != "valid":
                raise StaleEvidenceError("answer project state or memory changed before binding")
            memory = memory_context(self._conn, row["meeting_id"], binding["memory_scene"])
            segments, bindings = self._answer_evidence_bindings_locked(segments, row)
            if supersedes_suggestion_id:
                previous = self._conn.execute(
                    "SELECT 1 FROM suggestions WHERE suggestion_id = ? AND meeting_id = ? AND kind = 'answer'",
                    (supersedes_suggestion_id, row["meeting_id"]),
                ).fetchone()
                if previous is None:
                    raise ValueError("revised answer must refer to an answer in the same meeting")
            self._conn.execute(
                "UPDATE suggestions SET context_evidence_json = ?, source_evidence_json = ?, input_context_json = ?, supersedes_suggestion_id = ?, updated_at_ms = ? WHERE suggestion_id = ?",
                (json.dumps(bindings, ensure_ascii=False), json.dumps(list(source_evidence), ensure_ascii=False), json.dumps(binding, ensure_ascii=False), supersedes_suggestion_id, now_ms, suggestion_id),
            )
            return {**self._suggestion_dict(self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,),
            ).fetchone()), "context_segments": list(segments), "user_memory": memory}

    def _answer_evidence_bindings_locked(self, segments, row):
        if segments is None:
            # Select by the question anchor before limiting, and bind in
            # the same transaction. Later transcript must not push the
            # original context out of a snapshot tail or race this read.
            sources = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND transcript_seq <= ? "
                "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 12",
                (row["meeting_id"], row["evidence_transcript_seq"]),
            ).fetchall()
            segments = [self._segment_dict(source) for source in reversed(sources)]
        if not any(item.get("segment_id") == row["evidence_segment_id"] for item in segments):
            raise ValueError("answer context must include its question anchor")
        bindings: list[dict[str, Any]] = []
        seen: set[str] = set()
        for segment in segments:
            segment_id = _required(segment.get("segment_id"), "segment_id")
            if segment_id in seen:
                raise ValueError("answer context segment ids must be unique")
            seen.add(segment_id)
            evidence_hash = _required(segment.get("evidence_hash"), "evidence_hash")
            current = self._conn.execute(
                "SELECT evidence_hash, revision FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (row["meeting_id"], segment_id),
            ).fetchone()
            if current is None or current["evidence_hash"] != evidence_hash or int(current["revision"]) != int(segment.get("revision") or 1):
                raise StaleEvidenceError("answer context changed before binding")
            bindings.append({"segment_id": segment_id, "evidence_hash": evidence_hash, "revision": int(current["revision"])})
        return segments, bindings
