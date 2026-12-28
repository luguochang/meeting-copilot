from __future__ import annotations

import json
from typing import Mapping

from ..discussion_persistence import validate_participation_current_need
from ..knowledge_context import source_evidence_state
from .errors import IntelligenceDeadlineExceeded, IntelligenceEvidenceSuperseded, IntelligenceProjectionError
from .intelligence_context import _timing_ms
from .projection_utils import _compact_evidence
from .validation import _positive_int_or_error, _required


class IntelligenceEvidenceMixin:
    def _check_intelligence_bound_sources_locked(self, request):
        if request.document_sources and source_evidence_state(self._conn, request.meeting_id, request.document_sources) != "valid":
            raise IntelligenceEvidenceSuperseded("coach document source changed before projection")
        if request.input_binding:
            from ..user_memory import input_context_state
            request.check_input_context = input_context_state
            if input_context_state(self._conn, request.meeting_id, request.input_binding) != "valid":
                raise IntelligenceEvidenceSuperseded("coach project state or memory changed before projection")

    def _read_intelligence_job_locked(self, request):
        job_row = self._conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
            (request.job_id, request.meeting_id),
        ).fetchone()
        if job_row is None:
            raise IntelligenceProjectionError("intelligence response references an unknown job")
        request.metadata = json.loads(job_row["request_context_json"] or "{}")
        request.participation = request.metadata.get("profile") == "participation"
        request.state_only = request.participation and request.metadata.get("task_mode") == "discussion_state"
        if request.state_only and (request.intervention or request.decision or request.follow_up or request.revisions):
            raise IntelligenceProjectionError("discussion state may only project topic and state changes")
        if job_row["status"] == "cancelled" and job_row["error_class"] == "preempted_by_user_request":
            raise IntelligenceEvidenceSuperseded("automatic analysis was preempted by a user request")
        if request.participation and (
            job_row["status"] in {"cancelled", "failed"}
            or self._discussion_request_state_locked(request.meeting_id, request.metadata) != "valid"
        ):
            raise IntelligenceEvidenceSuperseded("participation discussion evidence is stale")
        deadline_at_ms = job_row["deadline_at_ms"]
        if deadline_at_ms is not None and request.now_ms >= int(deadline_at_ms) and not request.late_timeout_audit:
            # This barrier belongs next to the durable projection, rather
            # than the Provider timeout. A sidecar can finish after its
            # own timeout or after a new ASR final; neither may put an old
            # realtime card back into the meeting state.
            raise IntelligenceDeadlineExceeded("intelligence response arrived after its realtime deadline")
        request.covered_segments = set(self._job_evidence_segment_ids_locked(job_row))
        return job_row

    def _verify_intelligence_job_anchor_locked(self, request, job_row):
        own_revision_rows = self._conn.execute(
            "SELECT aggregate_id, payload_json FROM meeting_events "
            "WHERE meeting_id = ? AND type = 'transcript.segment.revised' AND causation_id = ?",
            (request.meeting_id, request.job_id),
        ).fetchall()
        own_revisions = [
            (str(row["aggregate_id"]), json.loads(row["payload_json"] or "{}"))
            for row in own_revision_rows
            if str(row["aggregate_id"]) in request.covered_segments
        ]
        evidence_row = self._conn.execute(
            "SELECT transcript_seq, evidence_hash FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (request.meeting_id, job_row["evidence_segment_id"]),
        ).fetchone()
        evidence_hash_is_current = evidence_row is not None and str(evidence_row["evidence_hash"]) == str(
            job_row["evidence_hash"]
        )
        evidence_hash_was_advanced_by_job = evidence_row is not None and any(
            segment_id == str(job_row["evidence_segment_id"])
            and str(payload.get("previous_evidence_hash") or "") == str(job_row["evidence_hash"])
            and str(payload.get("evidence_hash") or "") == str(evidence_row["evidence_hash"])
            for segment_id, payload in own_revisions
        )
        if (
            evidence_row is None
            or int(evidence_row["transcript_seq"]) != int(job_row["input_transcript_seq"])
            or not (evidence_hash_is_current or evidence_hash_was_advanced_by_job)
        ):
            raise IntelligenceEvidenceSuperseded("intelligence job evidence is stale")
        paragraph_row = self._conn.execute(
            "SELECT paragraph.revision FROM semantic_paragraphs paragraph "
            "JOIN semantic_paragraph_checkpoints mapping "
            "ON mapping.meeting_id = paragraph.meeting_id "
            "AND mapping.paragraph_id = paragraph.paragraph_id "
            "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
            (request.meeting_id, job_row["evidence_segment_id"]),
        ).fetchone()
        expected_paragraph_revision = int(job_row["input_version"]) + len(own_revisions)
        bound_answer = (
            job_row["trigger_type"] in {"answer_ready", "user_request"}
            and bool(job_row["work_item_id"])
        )
        if paragraph_row is None or (
            not (bound_answer or request.participation) and int(paragraph_row["revision"]) != expected_paragraph_revision
        ):
            raise IntelligenceEvidenceSuperseded("intelligence paragraph evidence is stale")

    def _verify_local_reflex_quote_locked(self, request):
        if request.is_local_reflex and isinstance(request.intervention, Mapping):
            evidence_ids = request.intervention.get("evidence_segment_ids")
            if not isinstance(evidence_ids, list) or not evidence_ids:
                raise IntelligenceProjectionError(
                    "local_reflex intervention requires transcript evidence"
                )
            normalized_ids = [str(item).strip() for item in evidence_ids]
            if any(not item or item not in request.covered_segments for item in normalized_ids):
                raise IntelligenceProjectionError(
                    "local_reflex intervention evidence is outside the job evidence"
                )
            quote = _required(
                str(request.intervention.get("evidence_quote") or ""),
                "evidence_quote",
            )
            normalized_quote = _compact_evidence(quote)
            context_evidence = request.event_context["evidence"]
            context_ids = [
                str(item).strip()
                for item in context_evidence.get("segment_ids") or []
                if str(item).strip()
            ]
            if (
                context_ids != normalized_ids
                or _compact_evidence(context_evidence.get("quote"))
                != normalized_quote
            ):
                raise IntelligenceProjectionError(
                    "local_reflex event context evidence does not match the intervention"
                )
            evidence_rows = self._conn.execute(
                "SELECT text, normalized_text FROM transcript_segments "
                f"WHERE meeting_id = ? AND segment_id IN ({','.join('?' for _ in normalized_ids)})",
                (request.meeting_id, *normalized_ids),
            ).fetchall()
            if not any(
                normalized_quote in _compact_evidence(str(row["normalized_text"]))
                or normalized_quote in _compact_evidence(str(row["text"]))
                for row in evidence_rows
            ):
                raise IntelligenceProjectionError(
                    "local_reflex intervention evidence quote is not present"
                )

    def _apply_intelligence_paragraph_revisions(self, publication, request):
        # Transcript revisions use their existing CAS implementation. Do this
        # before entity projection so stale evidence can never produce facts.
        publication.revision_count = 0
        publication.no_change_revisions: list[tuple[str, int]] = []
        for index, raw_revision in enumerate(request.revisions):
            if not isinstance(raw_revision, Mapping):
                raise IntelligenceProjectionError(f"paragraph revision {index} is invalid")
            segment_id = _required(str(raw_revision.get("target_id") or ""), "target_id")
            if segment_id not in request.covered_segments:
                raise IntelligenceProjectionError(f"intelligence revision is outside the job evidence: {segment_id}")
            corrected_text = _required(str(raw_revision.get("corrected_text") or ""), "corrected_text")
            expected_revision = _positive_int_or_error(
                raw_revision.get("expected_revision"),
                "expected_revision",
            )
            if not bool(raw_revision.get("changed")) and int(raw_revision.get("change_count") or 0) == 0:
                with self._lock:
                    row = self._conn.execute(
                        "SELECT revision FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                        (request.meeting_id, segment_id),
                    ).fetchone()
                if row is None or int(row["revision"]) != expected_revision:
                    raise IntelligenceProjectionError(f"intelligence revision is stale: {segment_id}")
                publication.no_change_revisions.append((segment_id, expected_revision))
                continue
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (request.meeting_id, segment_id),
                ).fetchone()
                revision_id = f"intelligence:{request.job_id}:{segment_id}:{expected_revision}"
                existing_revision = self._conn.execute(
                    "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                    (request.meeting_id, f"transcript.revision:{revision_id}"),
                ).fetchone()
            if existing_revision is not None:
                publication.revision_count += 1
                continue
            if row is None:
                raise IntelligenceProjectionError(f"intelligence revision references unknown segment: {segment_id}")
            if int(row["revision"]) != expected_revision:
                raise IntelligenceProjectionError(f"intelligence revision is stale: {segment_id}")
            committed = self.commit_transcript_revision(
                meeting_id=request.meeting_id,
                segment_id=segment_id,
                expected_evidence_hash=str(row["evidence_hash"]),
                corrected_text=corrected_text,
                revision_id=revision_id,
                now_ms=request.now_ms,
                correlation_id=request.meeting_id,
                causation_id=request.job_id,
            )
            if committed is None:
                raise IntelligenceProjectionError(f"intelligence revision lost its evidence: {segment_id}")
            publication.revision_count += 1

    def _find_applied_intelligence_event_locked(self, request):
        self._raise_if_tombstoned_locked(request.meeting_id)
        meeting = self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (request.meeting_id,)).fetchone()
        if meeting is None:
            raise KeyError(f"meeting not found: {request.meeting_id}")
        already_applied = self._conn.execute(
            "SELECT payload_json FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
            (request.meeting_id, request.event_key),
        ).fetchone()
        return already_applied

    def _check_intelligence_projection_deadline_locked(self, request, publication):
        # Re-read the wall clock after this worker has acquired the write
        # transaction. An asyncio cancellation cannot stop a running
        # ``to_thread`` call, so this is the authoritative barrier against
        # a handler that finishes or waits for SQLite after its deadline.
        projection_now_ms = self._observe_intelligence_projection_clock(request.now_ms)
        if request.is_local_reflex and isinstance(request.intervention, Mapping):
            valid_until_ms = _timing_ms(request.intervention.get("valid_until_ms"))
            if valid_until_ms is None or valid_until_ms <= projection_now_ms:
                raise IntelligenceProjectionError(
                    "local_reflex intervention expired before projection"
                )
        if self._suppress_late_coach_intervention(request, projection_now_ms):
            # The intervention payload has not been assembled yet, so the
            # transaction can safely emit the timeout decision instead of
            # publishing a card that crossed the product cutoff while
            # SQLite was being acquired.
            request.late_timeout_audit = True
        publication.job = self._conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
            (request.job_id, request.meeting_id),
        ).fetchone()
        publication.deadline_at_ms = publication.job["deadline_at_ms"] if publication.job else None
        if publication.job is not None and publication.job["status"] == "cancelled" and publication.job["error_class"] == "preempted_by_user_request":
            raise IntelligenceEvidenceSuperseded("automatic analysis was preempted during projection")
        if request.participation and (
            publication.job is None or publication.job["status"] in {"cancelled", "failed"}
            or self._discussion_request_state_locked(request.meeting_id, request.metadata) != "valid"
        ):
            raise IntelligenceEvidenceSuperseded("participation discussion changed during projection")
        self._validate_intelligence_need_locked(request, publication)
        if (
            publication.deadline_at_ms is not None
            and projection_now_ms >= int(publication.deadline_at_ms)
            and not request.late_timeout_audit
        ):
            raise IntelligenceDeadlineExceeded(
                "intelligence response crossed its realtime deadline before projection"
            )
        request.now_ms = projection_now_ms

    def _validate_intelligence_need_locked(self, request, publication):
        if request.metadata.get("current_need_contract") is not None:
            # Failed/timed-out/no-attempt decisions remain auditable without
            # inventing a model assessment. Any actual card or completed
            # silence must carry the current contract, rechecked in this
            # same write transaction against the frozen source versions.
            failed_without_assessment = (request.intervention is None and request.response.get("current_need") is None
                and isinstance(request.decision, Mapping)
                and request.decision.get("status") in {"failed", "timed_out", "not_triggered", "suppressed"})
            if not failed_without_assessment:
                frozen_ids = [item["segment_id"] for item in request.metadata["evidence"]]
                need_sources = {item["segment_id"]: str(item["normalized_text"] or item["text"]) for item in self._conn.execute(
                    "SELECT segment_id,text,normalized_text FROM transcript_segments WHERE meeting_id=? AND segment_id IN ("
                    + ",".join("?" for _ in frozen_ids) + ")", (request.meeting_id, *frozen_ids)).fetchall()}
                try:
                    publication.need = validate_participation_current_need(request.response.get("current_need"),
                        metadata=request.metadata, paragraphs_by_id=need_sources,
                        action="intervention" if request.intervention is not None else "silent")
                except ValueError as exc:
                    raise IntelligenceProjectionError(str(exc)) from exc

    def _mark_intelligence_no_change_locked(self, publication, request):
        for segment_id, expected_revision in publication.no_change_revisions:
            result = self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'no_change', "
                "correction_before_text = normalized_text, correction_after_text = normalized_text, "
                "correction_error_class = NULL, correction_updated_at_ms = ? "
                "WHERE meeting_id = ? AND segment_id = ? AND revision = ?",
                (request.now_ms, request.meeting_id, segment_id, expected_revision),
            )
            if result.rowcount != 1:
                raise IntelligenceProjectionError(f"intelligence no-change target is stale: {segment_id}")
