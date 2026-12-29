from __future__ import annotations

import os
import threading
from typing import Any, Callable

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from .offline_config import _configured_components, realtime_refiner_policy, refinement_capability
from .offline_worker import _ResidentOfflineRefiner

_REFINER_LOCK = threading.Lock()
_REFINER: _ResidentOfflineRefiner | None = None


def _get_resident_refiner() -> _ResidentOfflineRefiner:
    global _REFINER
    components = _configured_components()
    if any(path is None for path in components):
        # Capability checks normally guard this path, but startup/prewarm can
        # be raced or deliberately stubbed in tests. Do not turn a missing
        # optional local runtime into an application-wide AssertionError.
        raise RuntimeError("offline_refinement_components_missing")
    typed_components = tuple(components)
    with _REFINER_LOCK:
        if _REFINER is None or _REFINER.components != typed_components:
            if _REFINER is not None:
                _REFINER.shutdown()
                if not _REFINER.cleanup_complete():
                    # Retain the exact previous owner. A changed configuration
                    # must never silently route work to it or spawn beside it.
                    status = _REFINER.status()
                    code = status.get("last_error_code")
                    raise resource_guard.AsrResourceError(code if code in resource_guard.RESOURCE_ERROR_CODES else "asr_resource_guard_triggered")
            _REFINER = _ResidentOfflineRefiner(typed_components)  # type: ignore[arg-type]
        return _REFINER


def prewarm_refiner_worker(*, retry_failed: bool = False) -> bool:
    if not realtime_refiner_policy()["prewarm_enabled"]:
        return False
    if refinement_capability()["status"] != "ready":
        return False
    # Keep prewarm defensive when capability reporting is supplied by a
    # feature flag, a test double, or a stale runtime manifest. The actual
    # refinement call still returns a structured unavailable result.
    components = _configured_components()
    if any(path is None for path in components):
        return False
    timeout_s = max(1.0, float(os.environ.get("MEETING_COPILOT_REALTIME_REFINER_PREWARM_TIMEOUT_SECONDS") or 60.0))
    # Prewarm is a one-shot startup/explicit verification action, never an inference retry loop.
    try:
        return _get_resident_refiner().start(timeout_s=timeout_s, retry_failed=retry_failed)
    except resource_guard.AsrResourceError:
        # Offline ASR is optional at startup. Keep the previous exact owner
        # and its safe failure status without taking the online backend down.
        return False


def retain_refiner_for_meeting(meeting_id: str) -> bool:
    """Hold the resident model for the lifetime of a live meeting stream."""

    policy = realtime_refiner_policy()
    if not policy["realtime_refinement_enabled"]:
        return False
    if refinement_capability()["status"] != "ready":
        return False
    try:
        resident = _get_resident_refiner()
    except RuntimeError:
        return False
    return resident.retain_for_meeting(meeting_id, prewarm=bool(policy["prewarm_enabled"]))


def release_refiner_for_meeting(meeting_id: str) -> None:
    """Release a meeting lease without creating or starting a worker."""

    with _REFINER_LOCK:
        resident = _REFINER
    if resident is not None:
        resident.release_for_meeting(meeting_id)


def get_refiner_readiness_waiter(
    meeting_id: str,
) -> Callable[[float, threading.Event], bool] | None:
    """Return a passive waiter only for configured, retained prewarm capability."""

    if not realtime_refiner_policy()["prewarm_enabled"]:
        return None
    if refinement_capability()["status"] != "ready":
        return None
    with _REFINER_LOCK:
        resident = _REFINER
    return resident.readiness_waiter_for_meeting(meeting_id) if resident is not None else None


def refiner_resource_refusal_for_meeting(meeting_id: str) -> str | None:
    """Read a confirmed resource refusal for this prewarm stream's exact owner."""
    if not realtime_refiner_policy()["prewarm_enabled"]:
        return None
    with _REFINER_LOCK:
        resident = _REFINER
    return resident.resource_refusal_for_meeting(meeting_id) if resident is not None else None


def refiner_worker_status() -> dict[str, Any]:
    policy = realtime_refiner_policy()
    with _REFINER_LOCK:
        worker = _REFINER
    status = worker.status() if worker is not None else {
        "spawned": False,
        "process_running": False,
        "process_ready": False,
        "pid": None,
        "resource": {"last_error_code": None, "last_check": None},
        "process_start_count": 0,
        "completed_request_count": 0,
        "idle_unload_seconds": _ResidentOfflineRefiner._idle_unload_seconds(),
        "idle_age_seconds": None,
        "idle_unload_scheduled": False,
        "idle_unload_count": 0,
        "active_meeting_lease_count": 0,
        "closed": False,
        "meeting_prewarm_pending": False,
        "idle_unload_blocked_by_active_meeting": False,
        "last_stop_reason": None,
        "last_error_code": None,
        "last_exit_code": None,
        "recovery_required": False,
    }
    return {**status, "realtime_policy": policy}


def shutdown_refiner_worker() -> None:
    global _REFINER
    with _REFINER_LOCK:
        worker = _REFINER
        if worker is not None:
            worker.shutdown()
            if worker.cleanup_complete():
                _REFINER = None
