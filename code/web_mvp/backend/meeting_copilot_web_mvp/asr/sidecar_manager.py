"""Recognizer selection and the process-level resident FunASR owner."""
from __future__ import annotations

import os
import threading
from typing import Any, Mapping

from ..funasr_resident import (
    FunasrResidentBusyError,
    FunasrResidentSession,
    FunasrResidentUnavailableError,
    FunasrResidentWorkerManager,
)
from .constants import _log
from .engine_registry import SHERPA
from .engine_workers import LazySession, current_engine
from .funasr_sidecar import FunasrSidecarRecognizer
from .hotwords import session_hotwords
from .protocols import FakeStreamRecognizer, StreamRecognizer
from .runtime_config import (
    FUNASR_REALTIME_CHUNK_SIZE,
    FUNASR_REALTIME_PROFILE,
    _funasr_process_environment,
    _funasr_worker_command,
    _resolve_funasr_runtime,
)


def get_recognizer(session_id: str) -> StreamRecognizer:
    """Official WebSocket captures resolve only their explicitly selected engine."""
    controller = current_engine.get()
    if controller is not None:
        factory = _maybe_sherpa_sidecar if controller.capture_engine == SHERPA else _maybe_funasr_sidecar
        recognizer = factory(session_id)
        if recognizer is not None:
            return recognizer
        if controller.allow_demo:
            return FakeStreamRecognizer(session_id)
        unavailable = _UnavailableFunasrRecognizer("real_asr_sidecar_unavailable")
        unavailable.provider = controller.capture_engine
        return unavailable
    # Legacy direct callers may explicitly supply a test or standalone adapter.
    funasr = _maybe_funasr_sidecar(session_id)
    if funasr is not None:
        return funasr
    sherpa = _maybe_sherpa_sidecar(session_id)
    if sherpa is not None:
        return sherpa
    return FakeStreamRecognizer(session_id)


class _UnavailableFunasrRecognizer:
    provider = "funasr_realtime"
    provider_mode = "unavailable"
    is_mock = False
    fallback_used = True

    def __init__(self, reason: str):
        self.degradation_reasons = [reason]

    def recognize_chunk(self, pcm: bytes) -> list[dict[str, Any]]:
        raise FunasrResidentUnavailableError(self.degradation_reasons[0])

    def finalize(self) -> list[dict[str, Any]]:
        return []

    def abort(self) -> None:
        return None


_FUNASR_RESIDENT_MANAGER_LOCK = threading.Lock()
_FUNASR_RESIDENT_MANAGER: FunasrResidentWorkerManager | None = None


def _funasr_resident_enabled() -> bool:
    return os.environ.get("MEETING_COPILOT_FUNASR_RESIDENT", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _get_funasr_resident_manager() -> FunasrResidentWorkerManager:
    global _FUNASR_RESIDENT_MANAGER
    with _FUNASR_RESIDENT_MANAGER_LOCK:
        if _FUNASR_RESIDENT_MANAGER is None:
            runtime = _resolve_funasr_runtime()
            _FUNASR_RESIDENT_MANAGER = FunasrResidentWorkerManager(
                _funasr_worker_command(runtime=runtime),
                environment=_funasr_process_environment(runtime),
            )
        return _FUNASR_RESIDENT_MANAGER


def shutdown_funasr_resident_manager() -> None:
    """Terminate and reap the process-level worker during app shutdown/tests."""
    global _FUNASR_RESIDENT_MANAGER
    with _FUNASR_RESIDENT_MANAGER_LOCK:
        manager = _FUNASR_RESIDENT_MANAGER
        _FUNASR_RESIDENT_MANAGER = None
    if manager is not None:
        manager.shutdown()


def prewarm_funasr_resident_manager() -> bool:
    """Start loading the local model before the first meeting claims it."""
    if not _funasr_resident_enabled() or not funasr_realtime_available():
        return False
    try:
        manager = _get_funasr_resident_manager()
        manager.start()
        timeout_seconds = max(
            1.0,
            min(55.0, float(os.environ.get("MEETING_COPILOT_FUNASR_PREWARM_TIMEOUT_SECONDS") or 45.0)),
        )
        if not manager.wait_process_ready(timeout_seconds):
            status = manager.status()
            _log.warning(
                "asr.sidecar.funasr.resident_prewarm_not_ready",
                timeout_seconds=timeout_seconds,
                status=status,
            )
            return False
    except Exception as exc:
        _log.warning("asr.sidecar.funasr.resident_prewarm_failed", error=str(exc))
        return False
    return True


def funasr_resident_status() -> dict[str, Any]:
    with _FUNASR_RESIDENT_MANAGER_LOCK:
        manager = _FUNASR_RESIDENT_MANAGER
    if manager is None:
        return {
            "schema_version": "funasr_resident_status.v1",
            "spawned": False,
            "process_running": False,
            "process_ready": False,
            "pid": None,
            "generation": None,
            "active_session_id": None,
            "process_start_count": 0,
            "completed_session_count": 0,
            "last_exit_code": None,
            "last_error": None,
        }
    return manager.status()


def _maybe_funasr_sidecar(
    session_id: str,
) -> FunasrSidecarRecognizer | FunasrResidentSession | _UnavailableFunasrRecognizer | None:
    """Return a FunasrSidecarRecognizer if the funasr venv + worker exist, else None."""
    if controller := current_engine.get():
        return LazySession(controller, session_id)
    if not funasr_realtime_available():
        return None
    meeting_hotwords = session_hotwords(session_id)
    if _funasr_resident_enabled():
        try:
            recognizer = _get_funasr_resident_manager().create_session(
                session_id,
                hotwords=meeting_hotwords,
            )
            recognizer.asr_profile = FUNASR_REALTIME_PROFILE
            recognizer.chunk_size = list(FUNASR_REALTIME_CHUNK_SIZE)
            recognizer.inference_engine = _resolve_funasr_runtime().engine
            _log.info("asr.sidecar.funasr.resident_session_start", session_id=session_id)
            return recognizer
        except FunasrResidentBusyError:
            _log.warning("asr.sidecar.funasr.resident_busy", session_id=session_id)
            return _UnavailableFunasrRecognizer("funasr_resident_worker_busy")
        except Exception as exc:
            _log.warning("asr.sidecar.funasr.resident_spawn_failed", error=str(exc))
    try:
        return FunasrSidecarRecognizer(
            session_id,
            session_hotword_values=meeting_hotwords,
        )
    except Exception as exc:
        _log.warning("asr.sidecar.funasr.spawn_failed", error=str(exc))
        return None


def funasr_realtime_available(
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return true only when the local runtime and model files are ready.

    Passing a model name to FunASR allows ModelScope to download at runtime. The
    meeting product must fail closed instead of downloading an 840MB model during
    a live meeting, so the local model directory is part of readiness.
    """
    runtime = _resolve_funasr_runtime(environ)
    if runtime.errors or runtime.python is None or runtime.worker is None or runtime.model is None:
        return False
    model_ready = (
        (runtime.model / "model.onnx").is_file()
        and (runtime.model / "decoder.onnx").is_file()
        if runtime.engine == "onnx"
        else (runtime.model / "model.pt").is_file()
    )
    return (
        runtime.python.is_file()
        and runtime.worker.is_file()
        and runtime.model.is_dir()
        and model_ready
        and (runtime.model / "config.yaml").is_file()
    )


def _maybe_sherpa_sidecar(session_id: str) -> LazySession | None:
    controller = current_engine.get()
    return LazySession(controller, session_id) if controller else None


def take_prewarmed_manager():
    global _FUNASR_RESIDENT_MANAGER
    with _FUNASR_RESIDENT_MANAGER_LOCK:
        manager, _FUNASR_RESIDENT_MANAGER = _FUNASR_RESIDENT_MANAGER, None
        return manager
