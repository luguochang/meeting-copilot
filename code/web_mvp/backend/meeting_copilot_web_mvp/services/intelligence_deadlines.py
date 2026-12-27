from __future__ import annotations

import asyncio
import time
from typing import Any, Mapping

from meeting_copilot_web_mvp.realtime_intelligence import build_realtime_coach_provenance_decision
from meeting_copilot_web_mvp.realtime_provider_circuit import classify_realtime_provider_failure
from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded

from .intelligence_job_state import IntelligenceJobRun
from .provider_policy import _realtime_retry_after_ms


class IntelligenceDeadlinesMixin:
    async def _ij_within_job_deadline(self, run: IntelligenceJobRun, awaitable: Any) -> Any:
        if run.provider.job_deadline_at_ms is None:
            return await awaitable
        remaining_seconds = (run.provider.job_deadline_at_ms - time.time_ns() // 1_000_000) / 1_000
        if remaining_seconds <= 0:
            if isinstance(awaitable, asyncio.Future):
                awaitable.cancel()
            elif hasattr(awaitable, "close"):
                awaitable.close()
            raise IntelligenceDeadlineExceeded("intelligence job reached its realtime deadline before execution")
        try:
            async with asyncio.timeout(remaining_seconds):
                return await awaitable
        except TimeoutError as exc:
            raise IntelligenceDeadlineExceeded("intelligence job exceeded its realtime execution deadline") from exc

    async def _ij_within_soft_deadline(self, run: IntelligenceJobRun, awaitable: Any) -> Any:
        """Bound the whole Pi turn by the product usefulness cutoff."""

        if run.provider.soft_deadline_at_ms is None:
            return await self._ij_within_job_deadline(run, awaitable)
        remaining_seconds = (run.provider.soft_deadline_at_ms - time.time_ns() // 1_000_000) / 1_000
        if remaining_seconds <= 0:
            if isinstance(awaitable, asyncio.Future):
                awaitable.cancel()
            elif hasattr(awaitable, "close"):
                awaitable.close()
            error = IntelligenceDeadlineExceeded("realtime coach crossed its soft delivery cutoff before execution")
            error.code = "soft_deadline_exceeded"
            raise error
        try:
            async with asyncio.timeout(remaining_seconds):
                return await awaitable
        except TimeoutError as exc:
            error = IntelligenceDeadlineExceeded("realtime coach exceeded its soft delivery cutoff")
            error.code = "soft_deadline_exceeded"
            error.late_result_discarded = True
            raise error from exc

    def _ij_finish_provider_circuit(self, run: IntelligenceJobRun, outcome: Any) -> None:
        """Settle this job's shared admission from an observed outcome."""

        permit = run.admission.coach_circuit_permit
        if permit is None:
            return
        provider_attempted = (
            run.provider.semantic_provider_attempt_count + run.provider.coach_provider_attempt_count
        ) > 0
        failure_class = classify_realtime_provider_failure(outcome)
        if failure_class is None and provider_attempted and isinstance(outcome, IntelligenceDeadlineExceeded):
            failure_class = "timeout"
        if failure_class is not None:
            permit.record_failure(
                failure_class,
                retry_after_ms=_realtime_retry_after_ms(outcome),
            )
        elif isinstance(outcome, BaseException):
            # Cancellation or an orchestration/schema failure is not a
            # reliable Provider health observation.
            permit.release()
        elif isinstance(outcome, Mapping) and str(outcome.get("status") or "") == "failed":
            permit.record_failure(None)
        elif provider_attempted:
            permit.record_success()
        else:
            permit.release()
        run.admission.coach_circuit_permit = None

    def _ij_build_soft_timeout_result(
        self,
        run: IntelligenceJobRun,
        *,
        error_code: str = "soft_deadline_exceeded",
        late_result_discarded: bool = True,
    ) -> dict[str, Any]:
        """Build a silent Pi decision that is explicit about late delivery."""

        result = build_realtime_coach_provenance_decision(
            request=run.evidence.request,
            origin="pi",
            status="timed_out",
            status_reason="soft_deadline_exceeded",
            decision_reason="本轮未在实时窗口内形成可验证建议，已停止等待；迟到结果不会显示。",
        )
        timeout_metrics = dict(run.provider.coach_runtime_failure_metrics)
        timeout_metrics.update(
            {
                "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
                "soft_cutoff_triggered": True,
                "late_result_discarded": bool(late_result_discarded),
            }
        )
        result.update(
            {
                "runtime_requested": "pi",
                "runtime_used": "pi",
                "fallback_error_code": str(error_code)[:120],
                "fallback_reason": "soft_deadline_exceeded",
                "delivery_status": "too_late",
                "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
                "soft_cutoff_triggered": True,
                "late_result_discarded": bool(late_result_discarded),
                "agent_metrics": timeout_metrics,
            }
        )
        return result
