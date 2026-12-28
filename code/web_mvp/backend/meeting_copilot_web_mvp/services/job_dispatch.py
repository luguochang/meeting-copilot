from __future__ import annotations

import asyncio
import time
from typing import Any, Mapping

from .derivation_policy import _has_recoverable_semantic_quality_failure
from .runtime_policy import _run_coroutine_sync


class JobDispatchMixin:
    def _default_v2_correction_job_handler(self, job: dict[str, Any]) -> dict[str, Any]:
        """Synchronous compatibility facade for tests and legacy callers."""

        return _run_coroutine_sync(
            self._default_v2_correction_job_handler_async(
                job,
                run_once=self.app.state.run_asr_live_session_realtime_corrections_once,
            )
        )

    async def _default_v2_correction_job_handler_realtime(
        self,
        job: dict[str, Any],
    ) -> dict[str, Any]:
        return await self._default_v2_correction_job_handler_async(
            job,
            run_once=self.app.state.run_asr_live_session_realtime_corrections_once_async,
        )

    def _preview_segment_ids(self, preview: dict[str, Any]) -> set[str]:
        segment_ids = {
            str(span.get("segment_id") or "").strip()
            for span in preview.get("evidence_spans") or []
            if isinstance(span, dict)
        }
        segment_ids.update(str(segment_id).strip() for segment_id in preview.get("segment_batch") or [])
        segment_ids.discard("")
        return segment_ids

    async def _wait_for_blocked_quality_correction(
        self,
        job: dict[str, Any],
        *,
        timeout_seconds: float = 35.0,
    ) -> str:
        if self.v2_persistence is None:
            return "ready"
        record = self._get_asr_live_record_for_derivation(str(job["meeting_id"]))
        if not _has_recoverable_semantic_quality_failure(record):
            return "ready"

        deadline = time.monotonic() + timeout_seconds
        while True:
            current_job = self.v2_persistence.get_job(str(job["id"]))
            if current_job["status"] != "running":
                return "evidence_superseded_before_generation"
            correction_jobs = self.v2_persistence.list_jobs(
                meeting_id=str(job["meeting_id"]),
                lane="correction",
            )
            dependency_active = any(
                correction_job["evidence_segment_id"] == job["evidence_segment_id"]
                and correction_job["input_transcript_seq"] == job["input_transcript_seq"]
                and correction_job["status"] in {"pending", "running", "retry_wait"}
                for correction_job in correction_jobs
            )
            if not dependency_active:
                return "ready"
            if time.monotonic() >= deadline:
                return "correction_dependency_timeout"
            await asyncio.sleep(0.05)

    def _with_v2_intelligence_result_contract(self, result: Mapping[str, Any]) -> dict[str, Any]:
        """Separate execution outcome from the coach's product decision."""

        output = dict(result)
        coach = output.get("coach") if isinstance(output.get("coach"), Mapping) else {}
        availability = (
            output.get("provider_availability") if isinstance(output.get("provider_availability"), Mapping) else {}
        )
        status = str(coach.get("status") or "").strip().lower()
        reason = (
            str(
                coach.get("fallback_reason")
                or coach.get("status_reason")
                or availability.get("terminal_reason")
                or output.get("fallback_reason")
                or ""
            )
            .strip()
            .lower()
        )
        runtime_used = str(coach.get("runtime_used") or "").strip().lower()
        fallback_runtime = runtime_used == "local_reflex" and bool(
            coach.get("fallback_error_code") or coach.get("fallback_reason")
        )
        if status == "intervention" and fallback_runtime:
            execution_status, decision = "runtime_fallback", "recommendation"
        elif status == "intervention":
            execution_status, decision = "succeeded", "recommendation"
        elif status in {"timed_out"} or any(
            marker in reason for marker in ("timeout", "soft_deadline", "deadline_budget")
        ):
            execution_status, decision = "timeout", "watching"
        elif status in {"invalid", "invalid_output"} or "validation" in reason:
            execution_status, decision = "invalid_output", "no_change"
        elif (
            str(availability.get("terminal_status") or "").strip().lower() == "failed"
            or status in {"failed", "provider_error"}
            or any(marker in reason for marker in ("provider", "transport", "rate_limit", "circuit"))
        ):
            execution_status, decision = "provider_error", "no_change"
        elif status in {"stale", "evidence_stale"} or "stale" in reason or "superseded" in reason:
            execution_status, decision = "evidence_stale", "no_change"
        elif status in {"suppressed", "protected_silent", "silent", "no_change", "not_triggered", ""}:
            execution_status, decision = "succeeded", "no_change"
        else:
            execution_status, decision = "succeeded", "finding" if output.get("semantic") else "no_change"
        output.setdefault("schema_version", "v2_realtime_intelligence_job_output.v1")
        output["result_contract"] = "talktrace.assistance.result.v2"
        output["execution_status"] = execution_status
        output["decision"] = decision
        return output

    def _realtime_correction_job_coverage(
        self,
        meeting_id: str,
        expected_segment_ids: set[str],
    ) -> str | None:
        try:
            live_record = self.asr_live_repo.get(meeting_id)
        except KeyError:
            return None
        projection = dict(live_record.get("realtime_transcript_correction") or {})
        projection_status = str(projection.get("status") or "")
        if not projection_status or projection_status.startswith("disabled"):
            return None
        processed_segment_ids = {
            str(segment_id) for segment_id in projection.get("processed_segment_ids") or [] if str(segment_id)
        }
        unverified_segment_ids = {
            str(segment_id)
            for field in (
                "terminal_failed_segment_ids",
                "failed_segment_ids",
                "rejected_segment_ids",
                "skipped_segment_ids",
            )
            for segment_id in projection.get(field) or []
            if str(segment_id)
        }
        # The latest batch may fail after earlier batches checked real segments.
        # A failure status must not hide that partial coverage, and processed
        # includes terminally rejected/failed segments that remain unverified.
        covered = expected_segment_ids.intersection(processed_segment_ids) - unverified_segment_ids
        if covered:
            if projection_status in {"completed", "no_revision_needed"} and covered == expected_segment_ids:
                return "completed"
            return "partial"
        if processed_segment_ids or unverified_segment_ids or projection_status in {"completed", "no_revision_needed"}:
            return "none_verified"
        return None
