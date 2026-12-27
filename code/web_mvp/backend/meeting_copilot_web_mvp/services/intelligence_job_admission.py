from __future__ import annotations

import asyncio
import time
from typing import Any

from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded, IntelligenceEvidenceSuperseded


class IntelligenceJobAdmissionMixin:
    async def _default_v2_intelligence_job_handler(self, job: dict[str, Any]) -> dict[str, Any]:
        """Run local preflight before entering the dedicated Provider lane."""

        job_id = str(job.get("id") or "").strip()
        if not job_id:
            raise ValueError("intelligence job is missing id")
        if self._profile_disables_automatic_job(job):
            self.provider_lane_registry.release_deep(job_id)
            self.provider_lane_registry.release_realtime_reservation(job_id)
            return self._with_v2_intelligence_result_contract(self._profile_disabled_job_result())
        if (job.get("request_context") or {}).get("task_mode") == "discussion_state":
            return await self.app.state.v2_discussion_state_job_handler_impl(job)
        deep_job = str(job.get("trigger_type") or "").strip() in {
            "task_due",
            "user_request",
            "answer_ready",
            "discussion_update",
        }
        release_lane_reservation = (
            self.provider_lane_registry.release_deep
            if deep_job
            else self.provider_lane_registry.release_realtime_reservation
        )
        try:
            preflight = await self._default_v2_intelligence_job_handler_core(
                job,
                provider_lane_acquired=False,
            )
        except IntelligenceEvidenceSuperseded:
            release_lane_reservation(job_id)
            await self._enqueue_latest_v2_intelligence_after_supersession(job)
            raise
        except BaseException:
            release_lane_reservation(job_id)
            raise
        if preflight is not None:
            release_lane_reservation(job_id)
            return self._with_v2_intelligence_result_contract(preflight)
        # Existing databases may contain jobs created before the in-memory
        # lane registry existed. Reconcile those rows before reserving this worker.
        if deep_job:
            self._sync_deep_provider_reservations()
            self.provider_lane_registry.reserve_deep(job_id)
        else:
            self._sync_realtime_provider_reservations()
            self.provider_lane_registry.reserve_realtime(job_id)
        return await self._execute_in_intelligence_provider_lane(job, job_id, deep_job, release_lane_reservation)

    async def _execute_in_intelligence_provider_lane(self, job, job_id, deep_job, release_lane_reservation):
        lease = None
        raw_deadline = job.get("deadline_at_ms")
        deadline_at_ms = int(raw_deadline) if raw_deadline is not None else None
        try:
            while lease is None:
                lease = (
                    self.provider_lane_registry.try_acquire_deep(job_id)
                    if deep_job
                    else self.provider_lane_registry.try_acquire_realtime(job_id)
                )
                if lease is not None:
                    break
                now_ms = time.time_ns() // 1_000_000
                if deadline_at_ms is not None and now_ms >= deadline_at_ms:
                    raise IntelligenceDeadlineExceeded(
                        "intelligence job reached its provider lane deadline while waiting for lane capacity"
                    )
                sleep_seconds = 0.01
                if deadline_at_ms is not None:
                    sleep_seconds = min(
                        sleep_seconds,
                        max(0.001, (deadline_at_ms - now_ms) / 1_000),
                    )
                await asyncio.sleep(sleep_seconds)
            result = await self._default_v2_intelligence_job_handler_core(
                job,
                provider_lane_acquired=True,
            )
            if result is None:
                raise RuntimeError("Provider continuation returned a preflight sentinel")
            return self._with_v2_intelligence_result_contract(result)
        except IntelligenceEvidenceSuperseded:
            await self._enqueue_latest_v2_intelligence_after_supersession(job)
            raise
        finally:
            if lease is not None:
                lease.release()
            release_lane_reservation(job_id)
