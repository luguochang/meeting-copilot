from __future__ import annotations

import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from .offline_config import _CHECKPOINT_MODEL_NAMES, _startup_exception_name


@dataclass
class _RefinerGeneration:
    process: subprocess.Popen[str]
    ready: threading.Event = field(default_factory=threading.Event)
    responses: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)
    stderr_done: threading.Event = field(default_factory=threading.Event)
    metadata: dict[str, Any] = field(default_factory=dict)
    failure_code: str | None = None
    failure_lock: threading.Lock = field(default_factory=threading.Lock)
    monitor: resource_guard.OwnedPopenMonitor | None = None
    cold_lease: resource_guard.ColdStartLease | None = None
    lease_wait_started: bool = False
    startup_started_at: float = field(default_factory=time.monotonic)
    startup_finished_at: float | None = None
    startup_phase: str = "spawned"
    startup_stderr_lines: int = 0
    startup_exception: str | None = None
    startup_completed_model: str | None = None

    def record_startup_line(self, line: str) -> None:
        # Retain only fixed labels. A path, exception message, API key or ASR
        # text in the child stream must never become a diagnostic payload.
        with self.failure_lock:
            if self.startup_finished_at is not None:
                return
            self.startup_stderr_lines = min(10_000, self.startup_stderr_lines + 1)
            name = _startup_exception_name(line)
            if name:
                self.startup_exception = name
            if line.startswith("funasr_cpu_checkpoint_loader "):
                self.startup_phase = "model_loading"
                match = re.search(r"(?:^|\s)model=([A-Za-z_][A-Za-z0-9_]*)(?:\s|$)", line)
                if match and match.group(1) in _CHECKPOINT_MODEL_NAMES and " status=optimized " in line:
                    self.startup_completed_model = match.group(1)

    def finish_startup(self, phase: str) -> None:
        with self.failure_lock:
            if self.startup_finished_at is None:
                self.startup_finished_at = time.monotonic()
                self.startup_phase = phase

    def startup_diagnostics(self) -> dict[str, Any]:
        with self.failure_lock:
            finished = self.startup_finished_at or time.monotonic()
            return {"schema_version": "funasr_refiner_startup_diagnostics.v1", "phase": self.startup_phase,
                    "exception_name": self.startup_exception, "last_completed_model": self.startup_completed_model,
                    "stderr_line_count": self.startup_stderr_lines,
                    "elapsed_ms": min(600_000, max(0, round((finished - self.startup_started_at) * 1_000)))}

    def record_failure(self, code: str) -> str:
        with self.failure_lock:
            if self.failure_code not in resource_guard.RESOURCE_ERROR_CODES:
                if code in resource_guard.RESOURCE_ERROR_CODES or self.failure_code != "worker_out_of_memory":
                    self.failure_code = code
            return self.failure_code or code

    def release_cold_lease(self, *, ready: bool = False) -> None:
        with self.failure_lock:
            lease = self.cold_lease
            if lease is None:
                return
            watcher_closed = self.monitor is None or not self.monitor.is_alive
            if ready or (self.process.poll() is not None and watcher_closed):
                self.cold_lease = None
                lease.release()
            elif not self.lease_wait_started:
                self.lease_wait_started = True
                def wait_for_owned_exit() -> None:
                    self.process.wait()
                    if self.monitor is not None:
                        self.monitor.wait_closed()
                    self.release_cold_lease()
                threading.Thread(target=wait_for_owned_exit, daemon=True,
                                 name="funasr-cold-lease-exit").start()
