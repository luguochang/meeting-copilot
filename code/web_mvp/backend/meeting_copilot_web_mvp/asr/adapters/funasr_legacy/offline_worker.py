from __future__ import annotations

import os
import subprocess
import time
from typing import Any

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from .inference import _send_refinement
from .leases import _RefinerLeases
from .offline_config import WARMING_REFINEMENT_REASON, RefinementResult
from .offline_io import _RefinerIO
from .offline_start import _launch_refiner, _start_refiner_readers


class _ResidentOfflineRefiner(_RefinerLeases, _RefinerIO):
    def start(self, timeout_s: float = 60.0, *, retry_failed: bool = False) -> bool:
        created = False
        with self._lock:
            if self._closed:
                return False
            generation = self._generation
            running = generation is not None and generation.process.poll() is None
            if generation is not None and generation.failure_code in resource_guard.RESOURCE_ERROR_CODES:
                self._failure_locked(generation, code=generation.failure_code, exit_code=generation.process.poll())
            if running and not self._recovery_required:
                if self._ready_metadata:
                    return True
                # Join the existing cold start; concurrent callers never terminate it.
            else:
                if generation is not None and not running and not self._recovery_required:
                    self._failure_locked(generation, code=generation.failure_code or "worker_exited_before_ready",
                                         exit_code=generation.process.poll())
                if self._recovery_required and not retry_failed:
                    return False
                self._stop_locked(reason="restart")
                if not self.cleanup_complete():
                    # Cleanup has not acknowledged exit. Do not spawn a second
                    # heavy process or release its cold-start reservation.
                    return False
                launched, lease = _launch_refiner(self)
                if not launched:
                    return False
                generation, created = _start_refiner_readers(self, lease)
        assert generation is not None
        if not generation.ready.wait(timeout_s):
            with self._lock:
                if created and self._generation is generation:
                    exit_code = generation.process.poll()
                    code = generation.failure_code or ("worker_exited_before_ready" if exit_code is not None else "worker_start_timeout")
                    reason = "worker_exit" if exit_code is not None else "worker_start_timeout"
                    self._failure_locked(generation, code=code, exit_code=exit_code, reason=reason)
                    self._stop_locked(reason=reason, graceful_timeout_s=min(0.05, max(0.0, timeout_s)))
            return False
        with self._lock:
            if self._generation is generation and generation.failure_code and not generation.metadata:
                self._failure_locked(generation, code=generation.failure_code, exit_code=generation.process.poll())
            ready = bool(
                self._generation is generation
                and generation.process.poll() is None
                and self._ready_metadata
                and not self._recovery_required
                and generation.failure_code not in resource_guard.RESOURCE_ERROR_CODES
            )
            if ready:
                self._schedule_idle_unload_locked()
            return ready

    def refine_on_demand(self, pcm16: bytes, *, timeout_s: float) -> RefinementResult:
        """Prepare one retained generation in the background without joining startup."""

        # Background preparation briefly owns this lock while admitting/spawning
        # its child. Realtime callers must not queue behind that cold operation.
        if not self._lock.acquire(blocking=False):
            reason = WARMING_REFINEMENT_REASON if self._meeting_prewarm_pending else "offline_worker_busy"
            return RefinementResult(text="", status="unavailable", reason=reason)
        try:
            if self._closed:
                return RefinementResult(text="", status="failed", reason="offline_worker_closed")
            reason = self._resource_reason_locked("offline_worker_not_ready")
            if self._recovery_required:
                return RefinementResult(text="", status="failed", reason=self._last_error_code or reason)
            generation = self._generation
            if generation is not None and (generation.failure_code or generation.process.poll() is not None):
                self._failure_locked(generation, code=generation.failure_code or "worker_exited_before_ready",
                    exit_code=generation.process.poll())
                return RefinementResult(text="", status="failed", reason=self._last_error_code or reason)
            ready = bool(generation is not None and generation.process.poll() is None and self._ready_metadata)
            if not ready:
                # Only an actual retained live stream can demand optional loading.
                # Explicit file ASR continues to own its synchronous cold startup.
                if not self._active_meeting_leases:
                    return RefinementResult(text="", status="unavailable", reason="offline_worker_prewarm_required")
                self._schedule_meeting_prewarm_locked()
                if self._recovery_required:
                    return RefinementResult(text="", status="failed", reason=self._last_error_code or reason)
                # pending also covers the interval before a generation exists;
                # the daemon owns start()/ready.wait(), never this PCM request.
                return RefinementResult(text="", status="unavailable", reason=WARMING_REFINEMENT_REASON)
        finally:
            self._lock.release()
        return self.refine(pcm16, timeout_s=timeout_s, allow_cold_start=False)

    def refine(self, pcm16: bytes, *, timeout_s: float, retry_failed: bool = False,
               allow_cold_start: bool = True) -> RefinementResult:
        request_budget = max(0.01, float(timeout_s))
        deadline = time.monotonic() + request_budget
        try:
            configured_startup_timeout = float(os.environ.get("MEETING_COPILOT_REALTIME_REFINER_PREWARM_TIMEOUT_SECONDS") or 60.0)
        except (TypeError, ValueError):
            configured_startup_timeout = 60.0
        startup_timeout = min(max(0.01, configured_startup_timeout), request_budget)
        try:
            resource_guard.check_capacity(resource_guard.WARM_INFERENCE_PROFILE, len(pcm16), reader=self._memory_reader)
        except resource_guard.AsrResourceError as error:
            return RefinementResult(text="", status="failed", reason=error.code)
        # Startup waits must not hold the inference lock needed by the ready reader.
        if allow_cold_start and not self.start(timeout_s=startup_timeout, retry_failed=retry_failed):
            with self._lock:
                reason = self._resource_reason_locked("offline_worker_not_ready")
            return RefinementResult(text="", status="failed", reason=reason)
        # Waiting callers own their deadline, not the shared worker. A caller
        # that expires before sending must never stop an otherwise ready child.
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not self._lock.acquire(timeout=remaining):
            return RefinementResult(text="", status="failed", reason="offline_request_deadline_expired")
        try:
            generation = self._generation
            if generation is not None and generation.failure_code in resource_guard.RESOURCE_ERROR_CODES:
                self._failure_locked(generation, code=generation.failure_code, exit_code=generation.process.poll())
            if generation is None or generation.process.poll() is not None or self._recovery_required:
                reason = "offline_worker_not_ready" if allow_cold_start or self._recovery_required else "offline_worker_prewarm_required"
                return RefinementResult(text="", status="failed", reason=self._resource_reason_locked(reason))
            if not self._ready_metadata:
                # Live prewarm requests neither create a heavy child nor join
                # its long startup wait. Explicit prewarm/file ASR owns loading.
                reason = "offline_worker_not_ready" if allow_cold_start else "offline_worker_warming_up"
                return RefinementResult(text="", status="unavailable", reason=reason)
            if deadline - time.monotonic() <= 0:
                return RefinementResult(text="", status="failed", reason="offline_request_deadline_expired")
            self._cancel_idle_timer_locked()
            try:
                return _send_refinement(self, pcm16, deadline, generation)
            finally:
                self._schedule_idle_unload_locked()
        finally:
            self._lock.release()

    def status(self) -> dict[str, Any]:
        with self._lock:
            self._resource_reason_locked("offline_worker_not_ready")
            running = self._process is not None and self._process.poll() is None
            idle_seconds = self._idle_unload_seconds()
            idle_age = (
                max(0.0, time.monotonic() - self._last_activity_monotonic)
                if self._last_activity_monotonic is not None
                else None
            )
            return {
                **self._ready_metadata,
                "spawned": self._process is not None,
                "process_running": running,
                "process_ready": running and bool(self._ready_metadata),
                "pid": self._process.pid if running and self._process is not None else None,
                "process_start_count": self.process_start_count,
                "completed_request_count": self.completed_request_count,
                "idle_unload_seconds": idle_seconds,
                "idle_age_seconds": round(idle_age, 3) if idle_age is not None else None,
                "idle_unload_scheduled": self._idle_timer is not None,
                "idle_unload_count": self._idle_unload_count,
                "active_meeting_lease_count": len(self._active_meeting_leases),
                "closed": self._closed,
                "meeting_prewarm_pending": self._meeting_prewarm_pending,
                "idle_unload_blocked_by_active_meeting": bool(
                    self._active_meeting_leases
                ),
                "last_stop_reason": self._last_stop_reason,
                "last_error_code": self._last_error_code,
                "last_exit_code": self._last_exit_code,
                "recovery_required": self._recovery_required,
                "cleanup_incomplete": not self.cleanup_complete() and self._recovery_required,
                "startup_diagnostics": self._generation.startup_diagnostics() if self._generation else self._last_startup_diagnostics,
                "resource": {
                    "last_error_code": self._last_error_code if self._last_error_code in resource_guard.RESOURCE_ERROR_CODES else None,
                    "last_check": self._resource_check,
                },
            }

    def _stop_locked(
        self,
        *,
        reason: str,
        graceful_timeout_s: float = 2.0,
    ) -> None:
        self._cancel_idle_timer_locked()
        process = self._process
        generation = self._generation
        self._ready_metadata = {}
        if self._last_error_code not in resource_guard.RESOURCE_ERROR_CODES:
            self._last_stop_reason = reason
        if generation is not None:
            generation.ready.set()
            if generation.monitor is not None:
                if not generation.monitor.close():
                    generation.record_failure("asr_resource_guard_triggered")
                    self._failure_locked(generation, code=generation.failure_code, exit_code=process.poll() if process else None)
        if process is None:
            return
        if process.poll() is None:
            try:
                assert process.stdin is not None
                process.stdin.write('{"command":"shutdown"}\n')
                process.stdin.flush()
                process.wait(timeout=max(0.0, graceful_timeout_s))
            except (OSError, ValueError, subprocess.TimeoutExpired):
                try:
                    if generation is not None and generation.monitor is not None:
                        generation.monitor.stop_owned()
                    else:
                        resource_guard.OwnedPopenMonitor(process).stop_owned()
                except resource_guard.AsrResourceError as error:
                    self._last_error_code = error.code
                    self._last_stop_reason = error.code
                    self._recovery_required = True
        self._last_exit_code = process.poll()
        if generation is not None:
            if generation.monitor is not None and generation.monitor.failure is not None:
                self._failure_locked(generation, code=generation.monitor.failure.code, exit_code=self._last_exit_code)
            generation.release_cold_lease()
        if self.cleanup_complete():
            self._process = None
            self._generation = None
        if process.stdin is not None:
            try:
                process.stdin.close()
            except (OSError, ValueError):
                pass

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_locked(reason="shutdown")

    def cleanup_complete(self) -> bool:
        """A dead exact child and a stopped watcher acknowledge ownership end."""
        with self._lock:
            generation = self._generation
            process_exited = self._process is None or self._process.poll() is not None
            watcher_stopped = generation is None or generation.monitor is None or not generation.monitor.is_alive
            return process_exited and watcher_stopped
