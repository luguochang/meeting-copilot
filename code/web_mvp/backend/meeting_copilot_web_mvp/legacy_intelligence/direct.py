from __future__ import annotations

from typing import Any

from .coach_prompt import build_realtime_coach_messages
from .coach_response import parse_realtime_coach_response
from .provenance import _coach_run_id, _with_coach_provenance
from .request import RealtimeIntelligenceRequest
from .run import _notify_callback, _usage_dict


async def run_realtime_coach(
    *,
    request: RealtimeIntelligenceRequest,
    provider: Any,
    before_attempt: Any = None,
    on_usage: Any = None,
) -> dict[str, Any]:
    """Run the focused coach lane without coupling its failure to fact extraction."""

    if not hasattr(provider, "complete"):
        raise TypeError("provider must expose an async complete method")
    await _notify_callback(before_attempt, 1)
    result = await provider.complete(
        build_realtime_coach_messages(request),
        idempotency_key=f"{_coach_run_id(request)}:v1",
        temperature=0.1,
        max_completion_tokens=768,
    )
    await _notify_callback(on_usage, _usage_dict(result.usage), 1)
    intervention = parse_realtime_coach_response(result.content, request=request)
    if intervention is not None and intervention.confidence < 0.78:
        intervention = None
    return _with_coach_provenance(
        {
            "intervention": intervention,
            "transport_mode": result.transport_mode.value,
            "ttft_ms": result.timings.time_to_first_token_seconds * 1_000,
            "decision_latency_ms": max(
                0.0,
                float(result.timings.completed_at - result.timings.started_at) * 1_000,
            ),
            "usage": _usage_dict(result.usage),
            "model": result.model,
            "response_id": result.response_id,
            "finish_reason": result.finish_reason,
        },
        request=request,
        origin="direct_intelligence",
    )
