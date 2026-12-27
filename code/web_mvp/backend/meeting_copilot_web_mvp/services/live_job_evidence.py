from __future__ import annotations

import time
from typing import Any, Mapping

from meeting_copilot_web_mvp.coach_lifecycle import coach_decision_replaces_prior_intervention
from meeting_copilot_web_mvp.v2_persistence import INTELLIGENCE_MAX_BATCH_SEGMENTS

from .app_constants import _log
from .export_download import _v2_complete_transcript


class LiveJobEvidenceMixin:
    def _automatic_due_source_context(
        self,
        meeting_id: str, decision_id: str, *, target_seq: int | None = None,
        events: list[dict[str, Any]] | None = None, segments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any] | None:
        """Read the active card's original sources, not the newest job anchor.

        A latest transcript anchor is scheduling metadata. It never upgrades an
        old card's evidence or makes an unrelated audio track its new input.
        """
        events = self._all_v2_formal_events(meeting_id) if events is None else events
        active = None
        for event in reversed(events):
            payload = event.get("payload") or {}
            decision = payload.get("coach_decision") or {}
            if event.get("type") != "meeting.intelligence.applied" or not isinstance(decision, Mapping):
                continue
            if coach_decision_replaces_prior_intervention(payload, decision):
                active = event
                break
        if active is None:
            return None
        payload = active["payload"]
        decision = payload.get("coach_decision") or {}
        intervention = payload.get("coach_intervention") or {}
        if (str(decision.get("decision_id") or "") != decision_id
                or decision.get("status") != "intervention"
                or decision.get("lifecycle_action") != "retain"
                or decision.get("superseded_by") is not None
                or not isinstance(intervention, Mapping)):
            return None
        ids = list(intervention.get("evidence_segment_ids") or [])
        segments = _v2_complete_transcript(self.v2_persistence, meeting_id) if segments is None else segments
        by_id = {str(segment.get("segment_id")): segment for segment in segments}
        if not ids or any(str(segment_id) not in by_id for segment_id in ids):
            return None
        sources = [by_id[str(segment_id)] for segment_id in ids]
        observed_at = int(active.get("occurred_at_ms") or 0)
        if any(int(segment.get("updated_at_ms") or 0) > observed_at for segment in sources):
            return None
        quote = "".join(str(intervention.get("evidence_quote") or "").split())
        source_text = "".join("".join(str(segment.get("normalized_text") or segment.get("text") or "").split())
                              for segment in sources)
        if not quote or quote not in source_text:
            return None
        return self._due_source_context_binding(
            intervention, meeting_id, decision, sources, target_seq, segments, quote, source_text,
        )

    def _due_source_context_binding(
        self,
        intervention,
        meeting_id,
        decision,
        sources,
        target_seq,
        segments,
        quote,
        source_text,
    ):
        binding = intervention.get("input_context") or {}
        if binding:
            current = self.v2_persistence.get_coach_input_context(
                meeting_id,
                str(binding.get("memory_scene") or "general"),
            )["input_context"]
            if dict(binding) != current:
                return None
        document_sources = intervention.get("source_evidence") or decision.get("source_evidence") or []
        for evidence in document_sources:
            if self.knowledge_repository is None:
                return None
            try:
                self.knowledge_repository.validate_evidence(evidence, meeting_id=meeting_id)
            except (KeyError, ValueError):
                return None
        reference_seq = max(int(segment.get("transcript_seq") or 0) for segment in sources)
        end_seq = (
            target_seq
            if target_seq is not None
            else max(
                (int(segment.get("transcript_seq") or 0) for segment in segments),
                default=reference_seq,
            )
        )
        tracks = {str(segment.get("source_track") or "unknown") for segment in sources}
        scoped_fresh = [
            segment
            for segment in segments
            if reference_seq < int(segment.get("transcript_seq") or 0) <= end_seq
            and str(segment.get("source_track") or "unknown") in tracks
            and "".join(str(segment.get("normalized_text") or segment.get("text") or "").split())
            not in {"", quote, source_text}
        ]
        effective_seq = max(
            (int(segment.get("transcript_seq") or 0) for segment in scoped_fresh), default=reference_seq
        )
        return {
            "decision": dict(decision),
            "intervention": dict(intervention),
            "sources": sources,
            "reference_seq": reference_seq,
            "input_transcript_seq": effective_seq,
            "scoped_fresh_sequences": [int(segment.get("transcript_seq") or 0) for segment in scoped_fresh],
            "fresh_segments": scoped_fresh[-INTELLIGENCE_MAX_BATCH_SEGMENTS:],
            "document_sources": document_sources,
        }

    def _wait_for_v2_correction_jobs(
        self,
        meeting_id: str,
        *,
        timeout_seconds: float = 8.0,
    ) -> dict[str, Any]:
        if self.v2_persistence is None:
            return {"correction_degraded": True, "reason": "v2_persistence_unavailable"}
        lane = "correction"
        deadline = time.monotonic() + timeout_seconds
        while True:
            correction_jobs = self.v2_persistence.list_jobs(
                meeting_id=meeting_id,
                lane=lane,
            )
            active = [item for item in correction_jobs if item["status"] in {"pending", "running", "retry_wait"}]
            if active and all(
                item["status"] == "retry_wait" and item.get("error_class") == "ProviderRuntimeNotConfiguredDeferred"
                for item in active
            ):
                return {
                    "correction_degraded": True,
                    "reason": f"{lane}_provider_not_configured",
                    "lane": lane,
                    "job_count": len(correction_jobs),
                }
            if not active:
                return self._terminal_correction_coverage(meeting_id, correction_jobs, lane)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.1, remaining))
        _log.warning(
            "meeting.post_job.realtime_quality_wait_timeout",
            meeting_id=meeting_id,
            lane=lane,
            timeout_seconds=timeout_seconds,
        )
        return {
            "correction_degraded": True,
            "reason": f"{lane}_wait_timeout",
            "lane": lane,
        }

    def _terminal_correction_coverage(self, meeting_id, correction_jobs, lane):
        expected_ids = self.v2_persistence.canonical_review_segment_ids(meeting_id)
        succeeded = any(
            item["status"] == "succeeded" and item.get("evidence_segment_id") in expected_ids
            for item in correction_jobs
        )
        projection_coverage = self._realtime_correction_job_coverage(meeting_id, expected_ids)
        terminal_degraded_error = next(
            (
                str(item.get("error_class") or "")
                for item in correction_jobs
                if item["status"] == "failed"
                and str(item.get("error_class") or "")
                in {
                    "correction_provider_rates_not_configured",
                    "correction_provider_budget_exhausted",
                }
            ),
            None,
        )
        reason = None
        if not correction_jobs:
            reason = f"{lane}_jobs_missing"
        elif projection_coverage == "partial":
            reason = f"{lane}_partial_coverage"
        elif projection_coverage == "none_verified":
            reason = f"{lane}_no_verified_segments"
        elif projection_coverage != "completed" and not succeeded:
            reason = terminal_degraded_error or f"{lane}_has_no_successful_job"
        if reason:
            _log.warning(
                "meeting.post_job.realtime_quality_degraded",
                meeting_id=meeting_id,
                lane=lane,
                reason=reason,
            )
        return {
            "correction_degraded": reason is not None,
            "reason": reason,
            "lane": lane,
            "job_count": len(correction_jobs),
            "quality_source": "realtime_correction_projection"
            if correction_jobs and projection_coverage
            else "durable_jobs",
        }
