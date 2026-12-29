from __future__ import annotations

import math
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from .generation import _RefinerGeneration
from .offline_config import DEFAULT_REFINER_IDLE_UNLOAD_SECONDS, ONLINE_FINAL_RESOURCE_GUARD_ERRORS


class _RefinerLeases:
    def __init__(self, components: tuple[Path, Path, Path, Path, Path], *,
                 memory_reader: resource_guard.MemoryReader | None = None,
                 monitor_interval_s: float = 0.25) -> None:
        self.components = components
        self._lock = threading.RLock()
        self._process: subprocess.Popen[str] | None = None
        self._generation: _RefinerGeneration | None = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._ready = threading.Event()
        self._responses: queue.Queue[dict[str, Any]] = queue.Queue()
        self._ready_metadata: dict[str, Any] = {}
        self._idle_timer: threading.Timer | None = None
        self._last_activity_monotonic: float | None = None
        self._idle_unload_count = 0
        self._last_stop_reason: str | None = None
        self._last_error_code: str | None = None
        self._last_exit_code: int | None = None
        self._recovery_required = False
        self._memory_reader = memory_reader
        self._monitor_interval_s = monitor_interval_s
        self._resource_check: dict[str, Any] | None = None
        self._active_meeting_leases: set[str] = set()
        self._closed = False
        self._meeting_prewarm_pending = False
        self._last_startup_diagnostics: dict[str, Any] | None = None
        self.process_start_count = 0
        self.completed_request_count = 0

    @staticmethod
    def _idle_unload_seconds() -> float | None:
        raw = str(
            os.environ.get("MEETING_COPILOT_REALTIME_REFINER_IDLE_UNLOAD_SECONDS")
            or DEFAULT_REFINER_IDLE_UNLOAD_SECONDS
        ).strip()
        if raw.casefold() in {"0", "false", "no", "off", "disabled"}:
            return None
        try:
            seconds = float(raw)
        except ValueError:
            return DEFAULT_REFINER_IDLE_UNLOAD_SECONDS
        if not math.isfinite(seconds) or seconds <= 0:
            return DEFAULT_REFINER_IDLE_UNLOAD_SECONDS
        return max(0.01, seconds)

    def _cancel_idle_timer_locked(self) -> None:
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None:
            timer.cancel()

    def _schedule_idle_unload_locked(self, *, delay_seconds: float | None = None) -> None:
        self._cancel_idle_timer_locked()
        seconds = self._idle_unload_seconds() if delay_seconds is None else delay_seconds
        running = self._process is not None and self._process.poll() is None
        if (
            seconds is None
            or not running
            or not self._ready_metadata
            or self._active_meeting_leases
        ):
            return
        self._last_activity_monotonic = time.monotonic()
        timer = threading.Timer(seconds, self._idle_unload_if_due)
        timer.daemon = True
        timer.name = "funasr-offline-refiner-idle-unload"
        self._idle_timer = timer
        timer.start()

    def _idle_unload_if_due(self) -> None:
        with self._lock:
            self._idle_timer = None
            seconds = self._idle_unload_seconds()
            running = self._process is not None and self._process.poll() is None
            if seconds is None or not running or self._active_meeting_leases:
                return
            last_activity = self._last_activity_monotonic
            remaining = (
                seconds
                if last_activity is None
                else (last_activity + seconds) - time.monotonic()
            )
            if remaining > 0.005:
                self._schedule_idle_unload_locked(delay_seconds=remaining)
                return
            self._idle_unload_count += 1
            self._stop_locked(reason="idle_timeout")

    def retain_for_meeting(self, meeting_id: str, *, prewarm: bool = False) -> bool:
        """Prevent idle unload while one live meeting can still need refinement."""

        normalized = str(meeting_id or "").strip()
        if not normalized:
            raise ValueError("meeting_id is required")
        with self._lock:
            if self._closed:
                return False
            self._active_meeting_leases.add(normalized)
            self._cancel_idle_timer_locked()
            if prewarm:
                self._schedule_meeting_prewarm_locked()
            return True

    def _schedule_meeting_prewarm_locked(self) -> bool:
        """Prepare this exact owner once at stream admission, never per PCM."""

        if self._closed or self._meeting_prewarm_pending or self._recovery_required or not self._active_meeting_leases:
            return False
        if self._process is not None and self._process.poll() is None:
            # Either already ready or loading under an existing explicit start.
            return False
        self._meeting_prewarm_pending = True

        def prepare() -> None:
            try:
                with self._lock:
                    if self._closed or self._recovery_required or not self._active_meeting_leases:
                        return
                try:
                    timeout_s = float(os.environ.get("MEETING_COPILOT_REALTIME_REFINER_PREWARM_TIMEOUT_SECONDS") or 60.0)
                except (TypeError, ValueError):
                    timeout_s = 60.0
                if not math.isfinite(timeout_s):
                    timeout_s = 60.0
                # start() checks closed under the same lock immediately before
                # process creation, so shutdown cannot resurrect an old owner.
                self.start(timeout_s=max(1.0, timeout_s), retry_failed=False)
            except Exception:
                # Optional preparation must not crash online capture or retry
                # implicitly on every retain if the startup boundary fails.
                with self._lock:
                    if not self._closed:
                        self._last_error_code = self._last_error_code or "worker_prewarm_failed"
                        self._last_stop_reason = self._last_stop_reason or "worker_prewarm_failed"
                        self._recovery_required = True
            finally:
                with self._lock:
                    self._meeting_prewarm_pending = False

        try:
            threading.Thread(target=prepare, daemon=True, name="funasr-meeting-refiner-prewarm").start()
        except RuntimeError:
            self._meeting_prewarm_pending = False
            self._last_error_code = "worker_prewarm_failed"
            self._last_stop_reason = "worker_prewarm_failed"
            self._recovery_required = True
            return False
        return True

    def release_for_meeting(self, meeting_id: str) -> None:
        normalized = str(meeting_id or "").strip()
        if not normalized:
            raise ValueError("meeting_id is required")
        with self._lock:
            self._active_meeting_leases.discard(normalized)
            if not self._active_meeting_leases:
                self._schedule_idle_unload_locked()

    def readiness_waiter_for_meeting(
        self, meeting_id: str,
    ) -> Callable[[float, threading.Event], bool] | None:
        """Observe one retained prewarm generation without starting or stopping it."""

        with self._lock:
            if meeting_id not in self._active_meeting_leases:
                return None
            generation = self._generation
            expected_start_count = self.process_start_count + (generation is None)

        def wait_ready(timeout_s: float, cancelled: threading.Event) -> bool:
            nonlocal generation
            budget = float(timeout_s)
            if not math.isfinite(budget) or budget <= 0:
                return False
            deadline = time.monotonic() + budget
            while not cancelled.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                if not self._lock.acquire(timeout=min(0.05, remaining)):
                    continue
                try:
                    if self._closed or self._recovery_required or meeting_id not in self._active_meeting_leases:
                        return False
                    if generation is None:
                        # retain may have scheduled preparation before its child
                        # exists. Bind its first generation once, never a retry.
                        if self._generation is not None:
                            if self.process_start_count != expected_start_count:
                                return False
                            generation = self._generation
                        elif not self._meeting_prewarm_pending:
                            return False
                    if generation is not None:
                        if (self._generation is not generation
                                or self.process_start_count != expected_start_count
                                or generation.failure_code
                                or generation.process.poll() is not None):
                            return False
                        if generation.metadata and self._ready_metadata:
                            return not cancelled.is_set() and time.monotonic() < deadline
                finally:
                    self._lock.release()
                # Canceling asyncio.to_thread does not stop its thread. END and
                # disconnect signal this observer instead of stopping a shared
                # worker or waiting its entire startup budget at session close.
                cancelled.wait(min(0.05, max(0.0, deadline - time.monotonic())))
            return False

        return wait_ready

    def resource_refusal_for_meeting(self, meeting_id: str) -> str | None:
        """Observe a retained owner's resource refusal, never claim model readiness.

        A failed readiness observer alone is insufficient: cancellation,
        missing leases, model/transport failures, and uncertain probes remain
        failures. This observer neither prepares nor retries a generation.
        """
        with self._lock:
            if self._closed or meeting_id not in self._active_meeting_leases:
                return None
            generation = self._generation
            if generation is not None and generation.failure_code in ONLINE_FINAL_RESOURCE_GUARD_ERRORS:
                reason = generation.failure_code
            elif self._recovery_required:
                reason = self._last_error_code
            else:
                return None
            return reason if reason in ONLINE_FINAL_RESOURCE_GUARD_ERRORS else None
