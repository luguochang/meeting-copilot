from __future__ import annotations

import os
import subprocess
import threading

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from .generation import _RefinerGeneration
from .offline_config import _offline_environment


def _launch_refiner(self):
    lease = None
    try:
        # Non-Windows keeps its existing startup behavior; explicit
        # readers permit deterministic capacity tests on any OS.
        if os.name == "nt" or self._memory_reader is not None:
            lease = resource_guard.cold_start_lease()
        self._resource_check = resource_guard.check_capacity(
            resource_guard.COLD_LOAD_PROFILE, reader=self._memory_reader,
        ).as_dict()
    except resource_guard.AsrResourceError as error:
        if lease is not None:
            lease.release()
        self._last_error_code = error.code
        self._last_stop_reason = error.code
        self._last_exit_code = None
        self._resource_check = getattr(error, "capacity_check", self._resource_check)
        self._recovery_required = True
        return False, None
    self._ready_metadata = {}
    self._last_startup_diagnostics = None
    self._last_error_code = None
    self._last_exit_code = None
    self._recovery_required = False
    try:
        self._process = subprocess.Popen(
            self._command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", bufsize=1, env=_offline_environment(),
        )
    except OSError:
        if lease is not None:
            lease.release()
        self._process = None
        self._last_stop_reason = "worker_spawn_failed"
        self._last_error_code = "worker_spawn_failed"
        self._recovery_required = True
        return False, None
    return True, lease


def _start_refiner_readers(self, lease):
    generation = _RefinerGeneration(self._process, cold_lease=lease)
    generation.monitor = resource_guard.OwnedPopenMonitor(
        self._process, reader=self._memory_reader,
        on_failure=lambda error: self._resource_notification(generation, error),
        interval_s=self._monitor_interval_s,
    )
    self._generation = generation
    self._ready = generation.ready
    self._responses = generation.responses
    self._last_stop_reason = None
    self.process_start_count += 1
    created = True
    self._stderr_reader = threading.Thread(target=self._read_stderr, args=(generation,), daemon=True,
                                           name="funasr-offline-refiner-stderr")
    self._reader = threading.Thread(target=self._read_stdout, args=(generation,), daemon=True,
                                    name="funasr-offline-refiner-reader")
    self._stderr_reader.start()
    self._reader.start()
    generation.monitor.start()
    return generation, created
