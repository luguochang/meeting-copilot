from __future__ import annotations

import time
from typing import Any, Mapping, Sequence

from .direct import run_realtime_coach
from .pi_bridge import run_realtime_coach_via_pi
from .provenance import _with_coach_provenance
from .request import RealtimeIntelligenceRequest
from .timing import _can_fall_back_before_model_work, _pi_fallback_reason, _silent_pi_failure


def _pi_timeout_config(pi_provider_config, max_provider_timeout_ms):
    effective_pi_config = dict(pi_provider_config or {})
    if max_provider_timeout_ms is not None:
        bounded_timeout_ms = max(1, int(max_provider_timeout_ms))
        configured_timeout_ms = max(
            1,
            int(float(effective_pi_config.get("timeout_seconds") or 25.0) * 1_000),
        )
        effective_pi_config["timeout_seconds"] = min(
            configured_timeout_ms,
            bounded_timeout_ms,
        ) / 1_000
    return effective_pi_config


async def _direct_route(request, provider, before_attempt, on_usage):
    result = await run_realtime_coach(
        request=request,
        provider=provider,
        before_attempt=before_attempt,
        on_usage=on_usage,
    )
    return _with_coach_provenance(
        {
            **result,
            "runtime_requested": "direct",
            "runtime_used": "direct",
            "fallback_error_code": None,
            "fallback_reason": None,
        },
        request=request,
        origin="direct_intelligence",
    )


async def _route_pi_failure(
    request, soft_deadline_at_ms, effective_pi_config, exc, priority_mode,
    provider, before_attempt, on_usage, pi_provider_config,
):
    # Once the product window has closed, a transport/startup error
    # must not trigger a second request against the same gateway. The
    # caller still receives a durable, provenance-safe timeout marker.
    if (
        soft_deadline_at_ms is not None
        and time.time_ns() // 1_000_000 >= int(soft_deadline_at_ms)
    ):
        return _late_pi_result(request, effective_pi_config, exc, priority_mode, soft_deadline_at_ms)
    if _can_fall_back_before_model_work(exc):
        result = await run_realtime_coach(
            request=request,
            provider=provider,
            before_attempt=before_attempt,
            on_usage=on_usage,
        )
        return _with_coach_provenance(
            {
                **result,
                "runtime_requested": "pi",
                "runtime_used": "direct",
                "fallback_error_code": str(getattr(exc, "code", type(exc).__name__))[:120],
                "fallback_reason": _pi_fallback_reason(exc),
            },
            request=request,
            origin="direct_fallback",
            provider_lane="pi_deep" if priority_mode == "deep" else "realtime",
        )
    return _silent_pi_failure(
        request=request,
        provider_config=dict(pi_provider_config or {}),
        error=exc,
        priority_mode=priority_mode,
    )


def _late_pi_result(request, effective_pi_config, exc, priority_mode, soft_deadline_at_ms):
    result = _silent_pi_failure(
        request=request,
        provider_config=effective_pi_config,
        error=exc,
        priority_mode=priority_mode,
    )
    result.update(
        {
            "status": "timed_out",
            "status_reason": "soft_deadline_exceeded",
            "fallback_reason": "soft_deadline_exceeded",
            "delivery_status": "too_late",
            "soft_deadline_at_ms": int(soft_deadline_at_ms),
            "soft_cutoff_triggered": True,
            "late_result_discarded": True,
        }
    )
    metrics = dict(result.get("agent_metrics") or {})
    metrics.update(
        {
            "soft_deadline_at_ms": int(soft_deadline_at_ms),
            "soft_cutoff_triggered": True,
            "late_result_discarded": True,
        }
    )
    result["agent_metrics"] = metrics
    return result

async def run_realtime_coach_routed(
    *,
    request: RealtimeIntelligenceRequest,
    provider: Any,
    requested_runtime: str,
    pi_runtime: Any = None,
    pi_provider_config: Mapping[str, Any] | None = None,
    candidate_events: Sequence[Mapping[str, Any]] | None = None,
    before_attempt: Any = None,
    on_usage: Any = None,
    soft_deadline_at_ms: int | None = None,
    max_provider_timeout_ms: int | None = None,
    priority_mode: str = "realtime",
) -> dict[str, Any]:
    """Select direct or Pi execution and fail back to direct on Pi errors."""

    normalized_runtime = str(requested_runtime or "direct").strip().lower()
    if normalized_runtime == "pi":
        effective_pi_config = _pi_timeout_config(pi_provider_config, max_provider_timeout_ms)
        try:
            result = await run_realtime_coach_via_pi(
                request=request,
                pi_runtime=pi_runtime,
                provider_config=effective_pi_config,
                candidate_events=candidate_events,
                before_attempt=before_attempt,
                on_usage=on_usage,
                priority_mode=priority_mode,
            )
            return _with_coach_provenance(
                {
                    **result,
                    "runtime_requested": "pi",
                    "runtime_used": "pi",
                    "fallback_error_code": None,
                    "fallback_reason": None,
                },
                request=request,
                origin="pi",
                provider_lane="pi_deep" if priority_mode == "deep" else "realtime",
            )
        except Exception as exc:
            return await _route_pi_failure(
                request, soft_deadline_at_ms, effective_pi_config, exc, priority_mode,
                provider, before_attempt, on_usage, pi_provider_config,
            )
    return await _direct_route(request, provider, before_attempt, on_usage)
