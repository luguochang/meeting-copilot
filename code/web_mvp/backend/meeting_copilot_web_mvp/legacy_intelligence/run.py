from __future__ import annotations

import inspect
import json
from dataclasses import replace
from typing import Any

from .prompts import (
    build_realtime_intelligence_messages,
    dynamic_output_token_limit,
    parse_realtime_intelligence_response,
    realtime_intelligence_idempotency_key,
)
from .request import RealtimeIntelligenceRequest
from .responses import CoachIntervention, RealtimeIntelligenceResponse
from .rules import MAX_REPAIR_SOURCE_CHARACTERS
from .validation import IntelligenceResponseValidationError


def apply_coach_intervention(
    response: RealtimeIntelligenceResponse,
    intervention: CoachIntervention | None,
) -> RealtimeIntelligenceResponse:
    if not isinstance(response, RealtimeIntelligenceResponse):
        raise TypeError("response must be a RealtimeIntelligenceResponse")
    if intervention is None:
        return response
    if not isinstance(intervention, CoachIntervention):
        raise TypeError("intervention must be a CoachIntervention or None")
    return replace(response, follow_up=intervention.to_follow_up())


def build_realtime_intelligence_repair_messages(
    request: RealtimeIntelligenceRequest,
    *,
    invalid_content: Any,
    validation_error: IntelligenceResponseValidationError,
) -> list[dict[str, str]]:
    """Ask the provider once to repair structure without weakening evidence checks."""

    messages = build_realtime_intelligence_messages(request)
    bounded_content = str(invalid_content or "")[:MAX_REPAIR_SOURCE_CHARACTERS]
    messages.extend(
        [
            {"role": "assistant", "content": bounded_content},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "task": "repair_previous_response",
                        "validation_error": str(validation_error),
                        "rules": [
                            "Return only the complete JSON object required above.",
                            "Copy paragraph ids and revisions exactly from the original input.",
                            "Delete any item that cannot satisfy the evidence quote barrier.",
                            "Do not add facts, evidence, decisions, risks, owners, or deadlines.",
                        ],
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
        ]
    )
    return messages


def _provider_ttft_ms(timings: Any) -> float | None:
    seconds = timings.time_to_first_token_seconds
    return None if seconds is None else seconds * 1_000


async def _parse_or_repair(
    result, request, allow_repair, before_attempt, provider, first_result, output_token_limit,
    on_usage,
):
    first_validation_error: IntelligenceResponseValidationError | None = None
    try:
        response = parse_realtime_intelligence_response(result.content, request=request)
    except IntelligenceResponseValidationError as exc:
        if not allow_repair or exc.category not in {"structural", "truncated", "evidence"}:
            raise
        first_validation_error = exc
        await _notify_callback(before_attempt, 2)
        result = await provider.complete(
            build_realtime_intelligence_repair_messages(
                request,
                invalid_content=first_result.content,
                validation_error=exc,
            ),
            idempotency_key=f"{realtime_intelligence_idempotency_key(request)}:repair:v1",
            temperature=0,
            max_completion_tokens=output_token_limit,
        )
        await _notify_callback(on_usage, _usage_dict(result.usage), 2)
        response = parse_realtime_intelligence_response(result.content, request=request)
    return response, first_validation_error, result

async def run_realtime_intelligence(
    *,
    request: RealtimeIntelligenceRequest,
    provider: Any,
    on_delta: Any = None,
    before_attempt: Any = None,
    on_usage: Any = None,
    allow_repair: bool = True,
) -> dict[str, Any]:
    """Run one bounded provider call and validate it before returning semantics."""

    if not hasattr(provider, "complete"):
        raise TypeError("provider must expose an async complete method")
    output_token_limit = dynamic_output_token_limit(request.input_characters)
    await _notify_callback(before_attempt, 1)
    result = await provider.complete(
        build_realtime_intelligence_messages(request),
        on_delta=on_delta,
        idempotency_key=realtime_intelligence_idempotency_key(request),
        temperature=0.1,
        max_completion_tokens=output_token_limit,
    )
    first_result = result
    await _notify_callback(on_usage, _usage_dict(first_result.usage), 1)
    response, first_validation_error, result = await _parse_or_repair(
        result, request, allow_repair, before_attempt, provider, first_result, output_token_limit, on_usage,
    )
    usage = _combined_usage(first_result.usage, result.usage if result is not first_result else None)
    return {
        "response": response,
        "idempotency_key": realtime_intelligence_idempotency_key(request),
        "transport_mode": result.transport_mode.value,
        "fallback_reason": result.fallback_reason,
        "ttft_ms": _provider_ttft_ms(first_result.timings),
        "repair_ttft_ms": (
            _provider_ttft_ms(result.timings) if first_validation_error is not None else None
        ),
        "provider_attempt_count": 2 if first_validation_error is not None else 1,
        "repair_attempted": first_validation_error is not None,
        "timings": {
            "started_at": first_result.timings.started_at,
            "connected_at": first_result.timings.connected_at,
            "first_token_at": first_result.timings.first_token_at,
            "completed_at": result.timings.completed_at,
        },
        "usage": usage,
        "response_id": result.response_id,
        "model": result.model,
        "finish_reason": result.finish_reason,
    }


def _combined_usage(first: Any, second: Any = None) -> dict[str, int] | None:
    usages = [item for item in (first, second) if item is not None]
    if not usages:
        return None
    return {
        "prompt_tokens": sum(int(item.prompt_tokens) for item in usages),
        "completion_tokens": sum(int(item.completion_tokens) for item in usages),
        "total_tokens": sum(int(item.total_tokens) for item in usages),
    }


def _usage_dict(usage: Any) -> dict[str, int] | None:
    if usage is None:
        return None
    return {
        "prompt_tokens": int(usage.prompt_tokens),
        "completion_tokens": int(usage.completion_tokens),
        "total_tokens": int(usage.total_tokens),
    }


async def _notify_callback(callback: Any, *args: Any) -> None:
    if callback is None:
        return
    result = callback(*args)
    if inspect.isawaitable(result):
        await result
