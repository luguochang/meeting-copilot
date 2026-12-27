from __future__ import annotations

import math
from typing import Any, Mapping

from meeting_copilot_web_mvp.pipeline_trace import classify_pipeline_failure, observe_provider_timing

from .intelligence_job_state import ProviderAttemptTrace


class _TracedProvider:
    def __init__(self, trace_call, delegate: Any) -> None:
        self._trace_call = trace_call
        self._delegate = delegate

    async def complete(self, *args: Any, **kwargs: Any) -> Any:
        return await self._trace_call(self._delegate, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


class _TracedPiRuntime:
    def __init__(self, trace_call, delegate: Any) -> None:
        self._trace_call = trace_call
        self._delegate = delegate

    async def evaluate(self, *args: Any, **kwargs: Any) -> Any:
        return await self._trace_call(self._delegate, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


class IntelligenceProviderTraceMixin:
    def _ij_record_pi_failure_loop(self, trace: ProviderAttemptTrace, failure_metrics) -> None:
        observe_provider_timing(
            self.pipeline_traces,
            trace_id=str(trace.job["id"]),
            meeting_id=trace.meeting_id,
            job_id=str(trace.job["id"]),
            timings=failure_metrics.get("timings"),
        )
        loop_attributes: dict[str, Any] = {}
        for metric_name in ("turns", "tool_calls"):
            metric_value = failure_metrics.get(metric_name)
            if type(metric_value) is int and metric_value >= 0:
                loop_attributes[metric_name] = metric_value
        self._record_v2_provenance_stage(
            trace.job,
            "agent_tool_loop",
            status=("failed" if loop_attributes else "unavailable"),
            reason=("pi_runtime_failed" if loop_attributes else "bridge_response_unavailable"),
            attributes=loop_attributes,
        )

    def _ij_record_pi_failure_validation(self, trace: ProviderAttemptTrace, failure_metrics, exc) -> None:
        validation_ms = failure_metrics.get("response_validation_ms")
        validation_attributes = (
            {"duration_ms": float(validation_ms)}
            if isinstance(validation_ms, (int, float))
            and not isinstance(validation_ms, bool)
            and math.isfinite(float(validation_ms))
            and float(validation_ms) >= 0
            else None
        )
        validation_failure = classify_pipeline_failure(exc) == "validation_error"
        self._record_v2_provenance_stage(
            trace.job,
            "response_validation",
            status=("failed" if validation_failure else "unavailable"),
            reason=("response_rejected" if validation_failure else "bridge_response_unavailable"),
            attributes=validation_attributes,
        )

    def _ij_record_pi_success(self, trace: ProviderAttemptTrace, result) -> None:
        metrics = (
            dict(result.get("metrics"))
            if isinstance(result, Mapping) and isinstance(result.get("metrics"), Mapping)
            else {}
        )
        observe_provider_timing(
            self.pipeline_traces,
            trace_id=str(trace.job["id"]),
            meeting_id=trace.meeting_id,
            job_id=str(trace.job["id"]),
            timings=metrics.get("timings"),
        )
        loop_attributes = {}
        for metric_name in ("turns", "tool_calls"):
            metric_value = metrics.get(metric_name)
            if type(metric_value) is int and metric_value >= 0:
                loop_attributes[metric_name] = metric_value
        self._record_v2_provenance_stage(
            trace.job,
            "agent_tool_loop",
            attributes=loop_attributes,
        )
        validation_ms = metrics.get("response_validation_ms")
        validation_attributes = (
            {"duration_ms": float(validation_ms)}
            if isinstance(validation_ms, (int, float))
            and not isinstance(validation_ms, bool)
            and math.isfinite(float(validation_ms))
            and float(validation_ms) >= 0
            else None
        )
        self._record_v2_provenance_stage(
            trace.job,
            "response_validation",
            attributes=validation_attributes,
        )

    async def _ij_trace_complete(self, trace: ProviderAttemptTrace, delegate, *args: Any, **kwargs: Any) -> Any:
        context = trace.provider_attempt_context.get()
        try:
            result = await delegate.complete(*args, **kwargs)
        except BaseException as exc:
            if context is not None:
                self._ij_finish_provider_attempt(trace, context[0], error=exc)
            raise
        if context is not None:
            self._ij_finish_provider_attempt(trace, context[0])
        return result

    async def _ij_trace_evaluate(self, trace: ProviderAttemptTrace, delegate, *args: Any, **kwargs: Any) -> Any:
        context = trace.provider_attempt_context.get()
        try:
            result = await delegate.evaluate(*args, **kwargs)
        except BaseException as exc:
            if context is not None:
                self._ij_finish_provider_attempt(trace, context[0], error=exc)
            failure_metrics = (
                dict(getattr(exc, "metrics")) if isinstance(getattr(exc, "metrics", None), Mapping) else {}
            )
            self._ij_record_pi_failure_loop(trace, failure_metrics)
            self._ij_record_pi_failure_validation(trace, failure_metrics, exc)
            raise
        if context is not None:
            self._ij_finish_provider_attempt(trace, context[0])
        self._ij_record_pi_success(trace, result)
        return result
