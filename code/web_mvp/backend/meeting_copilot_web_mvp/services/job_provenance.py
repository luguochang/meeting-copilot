from __future__ import annotations

import asyncio
import time
from typing import Any, Mapping

from meeting_copilot_web_mvp import realtime_transcript_correction
from meeting_copilot_web_mvp.automatic_coach_policy import (
    is_automatic_participation_discussion,
    is_typed_automatic_participation_discussion,
)
from meeting_copilot_web_mvp.realtime_intelligence import RealtimeIntelligenceRequest
from meeting_copilot_web_mvp.v2_persistence import IntelligenceEvidenceSuperseded

from .app_constants import _log
from .correction_audit import AutomaticCoachCorrectionDeferred
from .intelligence_input import _v2_intelligence_source_track


class JobProvenanceMixin:
    def _mark_v2_job_stage(
        self,
        job: dict[str, Any],
        stage: str,
        *,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        # Legacy job_claimed is the handler's first observation, not the SQL
        # claim clock. Sample it only after the producer publishes this input.
        with self.pipeline_traces.publication_guard():
            self.pipeline_traces.observe(
                str(job["id"]),
                stage,
                meeting_id=str(job["meeting_id"]),
                job_id=str(job["id"]),
                generation_id=str(job.get("generation_id") or "") or None,
                attributes=attributes,
            )

    def _record_v2_provenance_stage(
        self,
        job: Mapping[str, Any],
        stage: str,
        *,
        status: str = "observed",
        reason: str | None = None,
        monotonic_ns: int | None = None,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        """Record one content-free W0 stage without affecting product work."""

        job_id = str(job.get("id") or "").strip()
        meeting_id = str(job.get("meeting_id") or "").strip()
        if not job_id or not meeting_id:
            return
        try:
            trace = self.pipeline_traces.create(
                trace_id=job_id,
                meeting_id=meeting_id,
                job_id=job_id,
                generation_id=str(job.get("generation_id") or "") or None,
            )
            trace.record_provenance_stage(
                stage,
                status=status,
                reason=reason,
                monotonic_ns=monotonic_ns,
                attributes=attributes,
            )
        except (KeyError, TypeError, ValueError):
            _log.debug(
                "meeting.v2.provenance_stage_update_skipped",
                job_id=job_id,
                stage=stage,
                error_class="trace_update_rejected",
            )

    async def _enqueue_latest_v2_intelligence_after_supersession(
        self,
        job: dict[str, Any],
    ) -> None:
        if self.v2_persistence is None or (job.get("request_context") or {}).get("profile") == "participation":
            return
        meeting_id = str(job["meeting_id"])
        if self._live_analysis_profile(meeting_id) == "participation":
            return
        replacement = await asyncio.to_thread(
            self.v2_persistence.enqueue_latest_intelligence,
            meeting_id=meeting_id,
            superseded_job_id=str(job["id"]),
            now_ms=time.time_ns() // 1_000_000,
        )
        executor = getattr(self.app.state, "v2_executor", None)
        if replacement is not None and executor is not None:
            executor.wake("intelligence")
        _log.info(
            "meeting.v2.intelligence_evidence_superseded",
            meeting_id=meeting_id,
            job_id=str(job["id"]),
            replacement_job_id=(str(replacement["id"]) if replacement is not None else None),
        )

    def _bounded_v2_correction_job_output(
        self,
        job: dict[str, Any],
        result: dict[str, Any],
        reconciliation: dict[str, Any],
    ) -> dict[str, Any]:
        gate = dict(result.get("gate") or {})
        status = dict(result.get("status") or {})
        gate_segment_count = len(gate.get("segment_ids") or gate.get("final_events") or [])
        return {
            "schema_version": "v2_correction_job_output.v1",
            "session_id": str(result.get("session_id") or job["meeting_id"]),
            "called": bool(result.get("called")),
            "revision_count": int(result.get("revision_count") or 0),
            "provider_revision_count": len(result.get("transcript_revisions") or []),
            "no_revision_segment_count": len(result.get("no_revision_segment_ids") or []),
            "gate": {
                "eligible": bool(gate.get("eligible")),
                "reason": str(gate.get("reason") or "unknown"),
                "segment_count": gate_segment_count,
                "total_chars": int(gate.get("total_chars") or 0),
                "elapsed_ms": int(gate.get("elapsed_ms") or 0),
                "retry_after_ms": int(gate.get("retry_after_ms") or 0),
                "oversized_segment_count": len(gate.get("oversized_segment_ids") or []),
                "policy_version": str(gate.get("policy_version") or realtime_transcript_correction.POLICY_VERSION),
            },
            "status": {
                "status": str(status.get("status") or "unknown"),
                "policy_version": str(status.get("policy_version") or realtime_transcript_correction.POLICY_VERSION),
                "processed_segment_count": len(status.get("processed_segment_ids") or []),
                "revised_segment_count": len(status.get("revised_segment_ids") or []),
                "skipped_segment_count": len(status.get("skipped_segment_ids") or []),
                "terminal_failed_segment_count": len(status.get("terminal_failed_segment_ids") or []),
            },
            "v2_reconciliation": reconciliation,
        }

    def _due_scoped_prior_jobs(self, source: Mapping[str, Any], jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # Durable job anchors include all tracks. Project only this card's
        # effective evidence before testing whether its input was already seen.
        decision_id = str(source["decision"]["decision_id"])
        scoped = []
        for prior in jobs:
            if prior.get("trigger_type") == "task_due" and str(prior.get("work_item_id") or "") == decision_id:
                anchor = int(prior.get("input_transcript_seq") or 0)
                effective = max(
                    (seq for seq in source["scoped_fresh_sequences"] if seq <= anchor),
                    default=int(source["reference_seq"]),
                )
                prior = {**prior, "input_transcript_seq": effective}
            scoped.append(prior)
        return scoped

    def _due_closure_request(self, meeting_id: str, source: Mapping[str, Any]) -> RealtimeIntelligenceRequest:
        return RealtimeIntelligenceRequest.from_payload(
            meeting_id=meeting_id,
            state_revision=max(1, int(source["input_transcript_seq"])),
            new_paragraphs=[
                {
                    "id": segment["segment_id"],
                    "text": segment.get("normalized_text") or segment.get("text") or "",
                    "source_track": _v2_intelligence_source_track(segment.get("source_track")),
                }
                for segment in source["fresh_segments"]
            ],
            context_paragraphs=[],
            rolling_state={"open_items": []},
        )

    def _defer_automatic_coach_for_correction(self, job: Mapping[str, Any]) -> None:
        if self.v2_persistence is None or not is_automatic_participation_discussion(job):
            return
        meeting_id = str(job["meeting_id"])
        if is_typed_automatic_participation_discussion(job):
            # All three runtime gates recheck the original frozen version,
            # including immediately before an actual Provider attempt.
            if self.v2_persistence.discussion_request_state(meeting_id, job["request_context"]) != "valid":
                raise IntelligenceEvidenceSuperseded("participation discussion changed before coach attempt")
            return
        if self.v2_persistence.has_pending_discussion_corrections(meeting_id):
            raise AutomaticCoachCorrectionDeferred()
