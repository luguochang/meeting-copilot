"""Compatibility API for existing ASR routes, providers and test injection points."""
# ruff: noqa: F401

from __future__ import annotations

import asyncio
import functools
import json
import math
import os
import queue
import struct
import subprocess
import threading
import time
import traceback
from asyncio import CancelledError as AsyncCancelledError
from asyncio import get_running_loop as _get_running_loop
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from sys import modules as _modules
from types import ModuleType as _ModuleType
from typing import Any, Callable, Mapping, Protocol

# Retained as a test injection point; realtime LLM correction is route-controlled.
from meeting_copilot_web_mvp.asr_correct import correct_transcript as _correct_transcript  # noqa: F401
from meeting_copilot_web_mvp.asr_live_events import (
    ASR_LIVE_SOURCE,
    ASR_LIVE_TRACE_KIND,
    build_asr_live_events,
    build_partial_hint_event,
)
from meeting_copilot_web_mvp.asr_refiner import (
    BACKGROUND_REFINEMENT_WARMING_REASON,
    ONLINE_FINAL_RESOURCE_GUARD_ERRORS,
    ONLINE_ONLY_REFINEMENT_REASON,
    RESOURCE_GUARD_ONLINE_FINAL_REASON,
    WARMING_ONLINE_FINAL_REASON,
    WARMING_REFINEMENT_REASON,
    RefinementResult,
    get_refiner_readiness_waiter,
    realtime_refiner_policy,
    refine_pcm_f32,
    refiner_resource_refusal_for_meeting,
    release_refiner_for_meeting,
    retain_refiner_for_meeting,
)
from meeting_copilot_web_mvp.asr_semantic_quality import BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER
from meeting_copilot_web_mvp.asr_semantic_quality import evaluate_semantic_quality
from meeting_copilot_web_mvp.audio_assets import (
    Float32PcmPayloadError,
    RealtimeWavAssetWriter,
    validate_float32_pcm_payload,
)
from meeting_copilot_web_mvp.degradation_controller import LEVEL_HEAVY, get_degradation_controller
from meeting_copilot_web_mvp.diarization_runtime import DiarizationRuntime
from meeting_copilot_web_mvp.funasr_resident import (
    FUNASR_BOUNDARY_ACK_TIMEOUT_S,
    FunasrResidentBoundaryTimeoutError,
    FunasrResidentBusyError,
    FunasrResidentSession,
    FunasrResidentUnavailableError,
    FunasrResidentWorkerManager,
)
from meeting_copilot_web_mvp.logging_config import get_logger
from meeting_copilot_web_mvp.meeting_preparation import (
    normalize_correction_mode,
    normalize_hotwords,
    normalize_meeting_id,
)
from meeting_copilot_web_mvp.native_pcm_protocol import PROTOCOL_NAME as NATIVE_PCM_PROTOCOL_NAME
from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmFrame, NativePcmProtocolError, NativePcmV2Decoder
from meeting_copilot_web_mvp.realtime_transcript_correction import POLICY_VERSION as REALTIME_CORRECTION_POLICY_VERSION
from meeting_copilot_web_mvp.transcript_normalizer import hotwords as _hotwords
from meeting_copilot_web_mvp.transcript_normalizer import normalize as _normalize_text

from .asr import sidecar_manager as _manager
from .asr.capture import (
    _ASR_BOUNDARY_DIAGNOSTIC_FIELDS,
    _ASR_DIAGNOSTIC_FIELDS,
    _ASR_WORKER_DIAGNOSTIC_FIELDS,
    _content_free_asr_diagnostics,
    _decode_native_pcm_payload,
    _float32_pcm_duration_ms,
    _float32_pcm_rms,
    _native_pcm_decoder,
    _native_pcm_event_identity,
    _source_qualified_streaming_events,
    _source_segment_namespace,
)
from .asr.constants import (
    ASR_CONFIDENCE_SOURCE_LEGACY_UNATTRIBUTED,
    ASR_CONFIDENCE_SOURCE_OFFLINE_UNAVAILABLE,
    ASR_CONFIDENCE_SOURCE_REALTIME_INVALID,
    ASR_CONFIDENCE_SOURCE_REALTIME_REPORTED,
    ASR_CONFIDENCE_SOURCE_REALTIME_UNAVAILABLE,
    ASR_READY_BUFFER_MAX_CHUNKS,
    ASR_READY_TIMEOUT_S,
    FUNASR_BOUNDARY_MAX_WAIT_ATTEMPTS,
    FUNASR_BOUNDARY_MAX_WAIT_S,
    FUNASR_BOUNDARY_MIN_WAIT_S,
    FUNASR_BOUNDARY_RECOVERY_WAIT_S,
    INCREMENTAL_ENDPOINT_TEXT_MAX_CHARS,
    LIVE_PROJECTION_MAX_EXTERNAL_REVISIONS,
    LIVE_PROJECTION_MAX_FINALS,
    LIVE_PROJECTION_MAX_PARTIALS,
    MAX_SESSION_HOTWORD_REGISTRATIONS,
    SIDECAR_GRACEFUL_DRAIN_AUDIO_FACTOR,
    SIDECAR_GRACEFUL_DRAIN_MARGIN_S,
    SIDECAR_GRACEFUL_DRAIN_MAX_S,
    SIDECAR_PROCESS_WAIT_TIMEOUT_S,
    SIDECAR_READER_DRAIN_TIMEOUT_S,
    SIDECAR_THREAD_JOIN_TIMEOUT_S,
    SIDECAR_WRITE_QUEUE_MAX_CHUNKS,
    SIDECAR_WRITER_DRAIN_TIMEOUT_S,
    STABLE_PARTIAL_CANDIDATE_MARKERS,
    STABLE_PARTIAL_CANDIDATE_MIN_CHARS,
    STABLE_PARTIAL_CANDIDATE_MIN_CONFIDENCE,
    STREAM_FLUSH_COMMAND,
    VAD_ENDPOINT_SILENCE_MS,
    VAD_INTERRUPTED_BACKFILL_MIN_VOICED_MS,
    VAD_MAX_SEGMENT_GRACE_MS,
    VAD_MAX_SEGMENT_MS,
    VAD_MIN_FINAL_TEXT_CHARS,
    VAD_PREROLL_MS,
    VAD_SILENCE_RMS_THRESHOLD,
    _log,
)
from .asr.funasr_sidecar import FunasrSidecarRecognizer
from .asr.helpers import (
    _asr_confidence_metadata,
    _blocked_recognizer_event,
    _bound_streaming_projection_events,
    _compact_cumulative_source_snapshots,
    _compact_text,
    _dedupe_values,
    _exception_origin,
    _funasr_source_segment_id,
    _is_meaningful_authoritative_final,
    _merge_incremental_chunk_text,
    _normalize_client_stream_event,
    _recognizer_provider_metadata,
    _refinement_degradation_reason,
    _session_scoped_segment_id,
    _should_block_recognizer,
    _should_queue_stable_partial_candidate,
    _uses_online_final_resource_guard,
    _uses_online_final_resource_policy,
    _uses_online_final_warming,
)
from .asr.hotwords import (
    _SESSION_HOTWORDS,
    _SESSION_HOTWORDS_LOCK,
    clear_session_hotwords,
    session_hotwords,
    set_session_hotwords,
)
from .asr.protocols import (
    AsrSidecarUnavailableError,
    FakeStreamRecognizer,
    StreamRecognizer,
    _FunasrBoundaryRecoveryFailed,
)
from .asr.recording_only import handle_recording_only_stream, reject_recording_stream
from .asr.runtime_config import (
    _FUNASR_ENGINE,
    _FUNASR_MODEL_DIR,
    _FUNASR_VENV_PY,
    _FUNASR_WORKER,
    _SHERPA_MODEL,
    _SHERPA_VENV_PY,
    _SHERPA_WORKER,
    FUNASR_REALTIME_CHUNK_SIZE,
    FUNASR_REALTIME_DECODER_CHUNK_LOOK_BACK,
    FUNASR_REALTIME_ENCODER_CHUNK_LOOK_BACK,
    FUNASR_REALTIME_PROFILE,
    _configured_local_path,
    _funasr_process_environment,
    _funasr_worker_command,
    _FunasrRuntimeConfig,
    _resolve_funasr_runtime,
)
from .asr.sherpa_sidecar import SherpaSidecarRecognizer
from .asr.sidecar_manager import (
    _FUNASR_RESIDENT_MANAGER_LOCK,
    _funasr_resident_enabled,
    _get_funasr_resident_manager,
    _maybe_funasr_sidecar,
    _maybe_sherpa_sidecar,
    _UnavailableFunasrRecognizer,
    funasr_realtime_available,
    funasr_resident_status,
    get_recognizer,
    prewarm_funasr_resident_manager,
    shutdown_funasr_resident_manager,
)
from .asr.sidecar_process import (
    _claim_sidecar_shutdown,
    _close_sidecar_pipe,
    _enqueue_sidecar_audio,
    _join_sidecar_thread,
    _kill_sidecar_process,
    _mark_clean_sidecar_exit,
    _mark_generation_terminal_locked,
    _record_sidecar_audio_written,
    _remaining_sidecar_shutdown_s,
    _restart_sidecar_generation,
    _shutdown_sidecar_generation,
    _sidecar_graceful_drain_timeout_s,
    _SidecarGeneration,
    _wait_and_reap_sidecar_process,
    _wait_for_sidecar_reader_drain,
)
from .asr.ws_session import WsSession as _WsSession
from .runtime_paths import (
    SOURCE_REPO_ROOT as _REPO_ROOT,
    RuntimeManifest,
    manifest_value,
    packaged_funasr_environment,
    read_runtime_manifest,
    resolve_manifest_component,
    venv_python_path,
)


class _WebSocketSession(_WsSession):
    """Map transport commands and frame outgoing hints on the original socket."""

    async def _process_recognizer_events(self, events, *, native_frame) -> None:
        websocket = self.websocket
        for ev in events:
            projected = self._project_worker_event(ev, native_frame)
            if projected is None:
                continue
            source_ev, ev = projected
            if ev.get("event_type") == "final":
                ev, outgoing_events = await self._recognizer_final_events(ev)
            if ev.get("event_type") != "final":
                ev = self._track_partial(source_ev, ev)
                outgoing_events = [ev]
                partial_hint = build_partial_hint_event(ev)
                if partial_hint:
                    key = str(partial_hint.get("payload", {}).get("dedupe_key") or partial_hint["id"])
                    if key not in self.sent_partial_hint_keys:
                        self.sent_partial_hint_keys.add(key)
                        outgoing_events.append(partial_hint)
                await self._persist_partial_events(ev, outgoing_events)
            for outgoing_event in outgoing_events:
                await websocket.send_text(json.dumps(outgoing_event, ensure_ascii=False))

    async def _dispatch_frame(self, msg: dict[str, Any]) -> bool:
        if msg.get("bytes") is not None:
            return not await self._accept_pcm(msg)
        elif msg.get("text") == STREAM_FLUSH_COMMAND:
            await self._flush_utterance()
        elif msg.get("text") == "END":
            return await self._finish_stream()
        return False


async def handle_stream(
    websocket,
    session_id: str,
    asr_live_repo=None,
    provider: str = "local_real_asr",
    *,
    allow_fake_fallback: bool = False,
    audio_source: str | None = None,
    audio_asset_data_dir: str | Path | None = None,
    l3_normalize_enabled: bool = True,
    correction_mode: str = "local_and_llm",
    on_final_committed: Callable[[dict[str, Any]], Any] | None = None,
    on_audio_chunk_committed: Callable[[dict[str, Any]], Any] | None = None,
    authorize_audio_chunk_commit: Callable[[dict[str, Any]], bool] | None = None,
    on_audio_active: Callable[[dict[str, Any]], Any] | None = None,
    on_audio_recording_started: Callable[[dict[str, Any]], Any] | None = None,
    on_audio_recording_sealed: Callable[[dict[str, Any]], Any] | None = None,
    on_audio_recording_setup_failed: Callable[[], Any] | None = None,
    audio_asset_lock: Any | None = None,
    diarization_persistence: Any | None = None,
    diarization_enabled: bool = False,
    diarization_sidecar_factory: Callable[..., Any] | None = None,
    pcm_protocol: str | None = None,
    native_track_id: str | None = None,
    native_capture_epoch: int | None = None,
    emit_transport_ready: bool = False,
) -> None:
    """Run a single ordered stream, persisting live events when a repository is supplied."""
    session = _WebSocketSession(
        websocket=websocket,
        session_id=session_id,
        asr_live_repo=asr_live_repo,
        provider=provider,
        allow_fake_fallback=allow_fake_fallback,
        audio_source=audio_source,
        audio_asset_data_dir=audio_asset_data_dir,
        l3_normalize_enabled=l3_normalize_enabled,
        correction_mode=correction_mode,
        on_final_committed=on_final_committed,
        on_audio_chunk_committed=on_audio_chunk_committed,
        authorize_audio_chunk_commit=authorize_audio_chunk_commit,
        on_audio_active=on_audio_active,
        on_audio_recording_started=on_audio_recording_started,
        on_audio_recording_sealed=on_audio_recording_sealed,
        on_audio_recording_setup_failed=on_audio_recording_setup_failed,
        audio_asset_lock=audio_asset_lock,
        diarization_persistence=diarization_persistence,
        diarization_enabled=diarization_enabled,
        diarization_sidecar_factory=diarization_sidecar_factory,
        pcm_protocol=pcm_protocol,
        native_track_id=native_track_id,
        native_capture_epoch=native_capture_epoch,
        emit_transport_ready=emit_transport_ready,
    )
    await session.run()


# A resident manager can be replaced or shut down between requests. Read its
# current value from the owner, rather than snapshotting it at import time.
def __getattr__(name: str):
    if name == "_FUNASR_RESIDENT_MANAGER":
        return _manager._FUNASR_RESIDENT_MANAGER
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _StreamFacade(_ModuleType):
    """Keep writes through historical patch points visible to direct importers."""

    def __setattr__(self, name, value):
        if name == "_FUNASR_RESIDENT_MANAGER":
            _manager._FUNASR_RESIDENT_MANAGER = value
            return
        if name in self.__dict__ and not name.startswith("__"):
            for target in _components:
                if name in vars(target):
                    setattr(target, name, value)
        super().__setattr__(name, value)


# All components have been imported by the public entry points at this stage.
_components = tuple(
    module for key, module in tuple(_modules.items()) if key.rpartition(".")[0] == f"{__package__}.asr" and module is not None
)
_modules[__name__].__class__ = _StreamFacade
