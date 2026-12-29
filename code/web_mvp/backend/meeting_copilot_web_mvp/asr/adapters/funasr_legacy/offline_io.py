from __future__ import annotations

import json
import subprocess

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from ....runtime_paths import SOURCE_REPO_ROOT
from .generation import _RefinerGeneration
from .offline_config import _path_env, _worker_failure_code


class _RefinerIO:
    def _command(self) -> list[str]:
        python, worker, model, vad, punc = self.components
        command = [
            str(python), str(worker),
            "--model", str(model),
            "--vad-model", str(vad),
            "--punc-model", str(punc),
            "--device", "cpu",
        ]
        hotwords = _path_env("MEETING_COPILOT_REALTIME_REFINER_HOTWORDS")
        if hotwords is None:
            default_hotwords = SOURCE_REPO_ROOT / "configs" / "asr_hotwords.json"
            hotwords = default_hotwords if default_hotwords.is_file() else None
        if hotwords is not None and hotwords.is_file():
            command.extend(["--hotword-manifest", str(hotwords)])
        return command

    def _read_stderr(self, generation: _RefinerGeneration) -> None:
        stream = generation.process.stderr
        try:
            if stream is not None:
                while line := stream.readline(8192):
                    generation.record_startup_line(line)
                    code = _worker_failure_code(line, startup=not bool(generation.metadata))
                    if code:
                        generation.record_failure(code)
        except (OSError, ValueError):
            pass
        finally:
            if stream is not None:
                stream.close()
            generation.stderr_done.set()

    def _failure_locked(self, generation: _RefinerGeneration, *, code: str, exit_code: int | None,
                        reason: str = "worker_exit") -> None:
        if self._generation is not generation:
            return
        if generation.failure_code in resource_guard.RESOURCE_ERROR_CODES:
            code = generation.failure_code
        if code in resource_guard.RESOURCE_ERROR_CODES:
            reason = code
            if generation.monitor is not None and generation.monitor.failure is not None:
                self._resource_check = getattr(generation.monitor.failure, "capacity_check", self._resource_check)
        self._last_error_code = code
        self._last_exit_code = exit_code
        self._last_stop_reason = reason
        self._recovery_required = True
        self._ready_metadata = {}
        if not generation.metadata:
            generation.finish_startup("failed")
        self._last_startup_diagnostics = generation.startup_diagnostics()

    @staticmethod
    def _resource_notification(generation: _RefinerGeneration, error: resource_guard.AsrResourceError) -> None:
        # Never acquire the inference lock: refine() holds it while waiting for
        # a response. Notify first so that a guard can interrupt that wait.
        code = generation.record_failure(error.code)
        generation.responses.put({"event_type": "worker_exit", "error_code": code})
        generation.ready.set()

    def _resource_reason_locked(self, fallback: str) -> str:
        generation = self._generation
        if generation is not None and generation.failure_code in resource_guard.RESOURCE_ERROR_CODES:
            self._failure_locked(generation, code=generation.failure_code, exit_code=generation.process.poll())
        return self._last_error_code if self._last_error_code in resource_guard.RESOURCE_ERROR_CODES else fallback

    def _read_stdout(self, generation: _RefinerGeneration) -> None:
        process = generation.process
        assert process.stdout is not None
        try:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("event_type") == "ready":
                    with self._lock:
                        if (self._generation is not generation or self._recovery_required
                                or generation.failure_code in resource_guard.RESOURCE_ERROR_CODES):
                            continue
                        generation.metadata = dict(event)
                        self._ready_metadata = generation.metadata
                        generation.finish_startup("ready")
                        self._last_startup_diagnostics = generation.startup_diagnostics()
                        generation.release_cold_lease(ready=True)
                        generation.ready.set()
                else:
                    generation.responses.put(dict(event))
        except (OSError, ValueError):
            pass
        finally:
            process.stdout.close()
            if generation.monitor is not None:
                generation.monitor.close()
            exit_code = process.poll()
            if exit_code is None:
                try:
                    exit_code = process.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    try:
                        if generation.monitor is not None:
                            exit_code = generation.monitor.stop_owned()
                        else:
                            exit_code = resource_guard.OwnedPopenMonitor(process).stop_owned()
                    except resource_guard.AsrResourceError as error:
                        generation.record_failure(error.code)
            generation.stderr_done.wait(0.5)
            code = generation.failure_code or ("worker_exited" if generation.metadata else "worker_exited_before_ready")
            # Release a request waiting under the inference lock before observing failure.
            code = generation.record_failure(code)
            generation.responses.put({"event_type": "worker_exit", "returncode": exit_code, "error_code": code})
            generation.ready.set()
            generation.release_cold_lease()
            with self._lock:
                self._failure_locked(generation, code=code, exit_code=exit_code)
