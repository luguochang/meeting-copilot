from __future__ import annotations

import asyncio
from typing import Any, Mapping

from meeting_copilot_web_mvp.realtime_intelligence import RealtimeIntelligenceResponse

from .app_constants import REALTIME_COACH_PI_PRIORITY_SEMANTIC_STATUS


def _pi_priority_intelligence_result(
    *,
    coach_result: Mapping[str, Any],
    model: str,
) -> dict[str, Any]:
    """Build an empty semantic envelope while preserving Pi timing evidence.

    The durable intelligence projection owns both semantic entities and the
    coach card. On a high-value Pi candidate, the card must not be discarded
    merely because the optional semantic extraction lane is slower. Keeping an
    empty, schema-valid response lets the normal evidence/deadline barriers
    run while making the deferred semantic work explicit in diagnostics.
    """

    raw_timings = coach_result.get("timings")
    timings = dict(raw_timings) if isinstance(raw_timings, Mapping) else {}
    return {
        "response": RealtimeIntelligenceResponse((), None, (), None),
        "idempotency_key": None,
        "transport_mode": "pi_agent_jsonl",
        "fallback_reason": REALTIME_COACH_PI_PRIORITY_SEMANTIC_STATUS,
        "ttft_ms": coach_result.get("ttft_ms"),
        "repair_ttft_ms": None,
        "provider_attempt_count": 0,
        "repair_attempted": False,
        "timings": timings,
        "usage": None,
        "response_id": None,
        "model": str(coach_result.get("model") or model),
        "finish_reason": "semantic_deferred_for_pi_priority",
        "semantic_branch_status": REALTIME_COACH_PI_PRIORITY_SEMANTIC_STATUS,
    }


async def _cancel_active_capture_tasks(
    active_capture_tasks: dict[str, set[asyncio.Task[Any]]],
) -> int:
    """Cancel live capture routes so their own finally blocks seal recording."""
    current_task = asyncio.current_task()
    tasks = {
        task
        for task_set in active_capture_tasks.values()
        for task in task_set
        if task is not current_task and not task.done()
    }
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    active_capture_tasks.clear()
    return len(tasks)
