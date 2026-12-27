from __future__ import annotations

import asyncio
import os
import threading
from typing import Any

from meeting_copilot_web_mvp.pi_coach_runtime import configured_coach_runtime
from meeting_copilot_web_mvp.v2_persistence import INTELLIGENCE_DEBOUNCE_MS

from .app_constants import REALTIME_INTELLIGENCE_DEBOUNCE_DEFAULT_MS


def _run_coroutine_sync(coroutine: Any) -> Any:
    """Bridge legacy synchronous callers without nesting ``asyncio.run``.

    The durable executor owns the native async path. A few API/test callers
    still invoke correction handlers synchronously, sometimes from a running
    event loop (for example a TestClient lifespan). In that case run the
    coroutine in a short-lived helper thread rather than attempting to nest
    event loops in the current thread.
    """

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)

    result: dict[str, Any] = {}
    failure: list[BaseException] = []

    def runner() -> None:
        try:
            result["value"] = asyncio.run(coroutine)
        except BaseException as exc:  # pragma: no cover - propagated below
            failure.append(exc)

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join()
    if failure:
        raise failure[0]
    return result.get("value")


def _positive_provider_lane_setting(name: str, default: int) -> int:
    """Read a bounded lane setting and fail closed on invalid configuration."""

    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a positive integer") from exc
    if value < 1 or value > 64:
        raise RuntimeError(f"{name} must be between 1 and 64")
    return value


def _pi_local_reflex_first_enabled() -> bool:
    """Keep the low-latency reflex policy explicit for controlled Pi runs.

    The default preserves the existing safety behavior for deployments that
    have not opted into a real Provider evaluation. Setting this to ``0``
    makes an eligible Pi request enter the agent lane first; the existing
    timeout/unavailable path still supplies the evidence-bound local fallback.
    """

    return str(os.environ.get("MEETING_COPILOT_PI_LOCAL_REFLEX_FIRST", "1")).strip().lower() not in {
        "0",
        "false",
        "off",
        "no",
    }


def _realtime_intelligence_debounce_ms() -> int:
    raw = os.environ.get("MEETING_COPILOT_REALTIME_INTELLIGENCE_DEBOUNCE_MS")
    if raw is None or not raw.strip():
        return REALTIME_INTELLIGENCE_DEBOUNCE_DEFAULT_MS
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError("MEETING_COPILOT_REALTIME_INTELLIGENCE_DEBOUNCE_MS must be an integer") from exc
    if value < 0 or value > INTELLIGENCE_DEBOUNCE_MS:
        raise RuntimeError(
            f"MEETING_COPILOT_REALTIME_INTELLIGENCE_DEBOUNCE_MS must be between 0 and {INTELLIGENCE_DEBOUNCE_MS}"
        )
    return value


def _coach_enabled_by_environment() -> bool:
    return os.environ.get("MEETING_COPILOT_REALTIME_COACH_ENABLED", "1").strip().lower() not in {
        "0",
        "false",
        "off",
        "no",
    }


def _configured_intelligence_debounce_for_app(
    semantic_projection_mode: str,
) -> int | None:
    """Shorten only the Pi-backed live lane; preserve direct/legacy timing."""

    if str(semantic_projection_mode or "").strip().lower() != "llm_first":
        return None
    if not _coach_enabled_by_environment() or configured_coach_runtime() != "pi":
        return None
    return _realtime_intelligence_debounce_ms()
