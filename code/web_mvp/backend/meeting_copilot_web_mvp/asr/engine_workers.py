"""Resident worker protocol adapters. The backend never imports the native ASR libraries."""
from __future__ import annotations

import threading
import time
from contextvars import ContextVar
from typing import Any

from ..funasr_resident import (
    WRITE_QUEUE_MAX_AUDIO_COMMANDS,
    FunasrResidentBusyError,
    FunasrResidentWorkerManager,
    _FunasrResidentWorkerSlot,
)
from .engine_registry import EngineError, EngineSpec, FUNASR, SHERPA
from .hotwords import session_hotwords
from .worker_process import WorkerProcess


# A capture owns its binding even if another FastAPI application exists in this process.
current_engine: ContextVar[Any] = ContextVar("meeting_stream_engine", default=None)


class _ReportingSlot(_FunasrResidentWorkerSlot):
    def send_audio(self, session, pcm):
        # A buffered prefix may arrive faster than the pipe writer. Let it drain
        # without holding the slot lock or using the reserved control capacity.
        deadline = time.monotonic() + 2.0
        while True:
            with self._lock:
                generation = self._require_active_generation_locked(session)
                if generation.write_queue.qsize() < WRITE_QUEUE_MAX_AUDIO_COMMANDS:
                    return super().send_audio(session, pcm)
            if time.monotonic() >= deadline:
                raise EngineError("识别队列超时，请从录音恢复文字。")
            time.sleep(0.005)

    def _dispatch_event(self, generation, event):
        if event.get("event_type") == "ready" and not event.get("session_id"):
            with self._lock:
                if self._generation is generation and not generation.terminal:
                    self._identity = {k: event[k] for k in ("torch_loaded", "funasr_loaded") if k in event}
                    pid = generation.process.identify()
                    self._identity["pid"] = event.get("pid", pid)
        super()._dispatch_event(generation, event)

    def _handle_process_exit(self, generation, exit_code):
        try:
            generation.process.reap_child()
        finally:
            super()._handle_process_exit(generation, exit_code)

    def status(self):
        with self._lock:
            result = super().status()
            if result["process_ready"]:
                result.update(getattr(self, "_identity", {}))
            return result


class EngineWorkers(FunasrResidentWorkerManager):
    def __init__(self, spec: EngineSpec):
        command, env = spec.command()
        super().__init__(command, environment=env, popen_factory=WorkerProcess)
        self.spec = spec

    def _new_slot_locked(self):
        if len(self._slots) >= self._max_workers:
            raise FunasrResidentBusyError("语音轨道已占满。")
        slot = _ReportingSlot(self._command, environment=self._environment,
                              popen_factory=self._popen_factory, worker_id=len(self._slots) + 1)
        self._slots.append(slot)
        return slot

    def shutdown(self):
        super().shutdown()
        for slot in self._slots:
            generation = slot._generation
            if generation is not None and generation.process.poll() is None:
                raise EngineError("语音进程仍在退出，暂不能切换引擎。")
            if generation is not None:
                generation.process.reap_child()


class LazySession:
    """Start recognition off the event loop while the socket writes its first samples."""

    provider_mode = "real"
    is_mock = False
    fallback_used = False
    record_on_load_failure = True

    def __init__(self, controller, session_id: str):
        self.controller = controller
        self.session_id = session_id
        self.inference_engine = controller.capture_engine
        self.provider = "funasr_realtime" if self.inference_engine == FUNASR else SHERPA
        self.asr_profile = self.inference_engine
        self._lock = threading.Lock()
        self._aborted = threading.Event()
        self._session = None

    def wait_ready(self, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        manager = self.controller.wait_ready(timeout, self._aborted)
        if manager is None:
            return False
        with self._lock:
            if self._aborted.is_set():
                return False
            terms = session_hotwords(self.session_id) if self.inference_engine == FUNASR else ()
            self._session = manager.create_session(self.session_id, hotwords=terms)
        return self._session.wait_ready(max(0.0, deadline - time.monotonic()))

    def abort(self):
        self._aborted.set()
        with self._lock:
            session = self._session
        if session is not None:
            session.abort()

    def recognize_chunk(self, pcm):
        events = self._session.recognize_chunk(pcm)
        if self.inference_engine == SHERPA:
            # A resident worker emits empty preview placeholders between actual results.
            return [e for e in events if e.get("text") or e.get("event_type") != "partial"]
        return events

    def finalize(self):
        return self._session.finalize()

    def __getattr__(self, name):
        session = self.__dict__.get("_session")
        if session is not None:
            return getattr(session, name)
        raise AttributeError(name)
