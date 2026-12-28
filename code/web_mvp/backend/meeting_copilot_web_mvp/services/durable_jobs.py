from __future__ import annotations

import inspect
import time
from typing import Any, Mapping


class DurableJobsMixin:
    async def _run_v2_correction_job(self, job: dict[str, Any]) -> dict[str, Any]:
        self._mark_v2_job_stage(job, "job_claimed", attributes={"lane": "correction"})
        # Preserve the established injection seam used by import/replay tests
        # and local integrations. Only the built-in handler uses the native
        # async transport; an explicitly replaced handler keeps its own
        # sync/async contract.
        handler = self.app.state.v2_correction_job_handler_impl
        if handler is not self.app.state._v2_default_correction_job_handler:
            result = handler(job)
            if inspect.isawaitable(result):
                return await result
            return result
        return await self.app.state.v2_correction_job_handler_async_impl(job)

    async def _run_v2_intelligence_job(self, job: dict[str, Any]) -> dict[str, Any]:
        with self.pipeline_traces.publication_guard():
            claimed_at_ms = time.time_ns() // 1_000_000
            self._mark_v2_job_stage(
                job,
                "job_claimed",
                attributes={
                    "lane": (
                        "discussion_state"
                        if (job.get("request_context") or {}).get("task_mode") == "discussion_state"
                        else "pi_deep"
                        if str(job.get("trigger_type") or "").strip()
                        in {"task_due", "user_request", "answer_ready", "discussion_update"}
                        else "intelligence"
                    ),
                    "job_queue_latency_ms": max(
                        0,
                        claimed_at_ms - int(job.get("created_at_ms") or claimed_at_ms),
                    ),
                },
            )
        return await self.app.state.v2_intelligence_job_handler_impl(job)

    def _run_v2_suggestion_job(self, job: dict[str, Any]) -> Any:
        self._mark_v2_job_stage(job, "job_claimed", attributes={"lane": "suggestion"})
        return self.app.state.v2_suggestion_job_handler_impl(job)

    def _run_v2_answer_job(self, job: dict[str, Any]) -> Any:
        self._mark_v2_job_stage(job, "job_claimed", attributes={"lane": "answer"})
        return self.app.state.v2_answer_job_handler_impl(job)

    def _record_v2_job_lifecycle(self, event: Mapping[str, Any]) -> None:
        # The executor's lifecycle_at_monotonic_ns stays unchanged, even when
        # SQL already claimed the row while its producer was still publishing.
        with self.pipeline_traces.publication_guard():
            self._record_v2_job_lifecycle_published(event)
