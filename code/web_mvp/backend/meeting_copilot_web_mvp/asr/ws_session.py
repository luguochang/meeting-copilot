"""Coordinate one meeting stream from transport acceptance to executor shutdown."""

from __future__ import annotations

import asyncio
import functools
import json
import threading
from abc import ABC, abstractmethod
from asyncio import CancelledError as AsyncCancelledError
from asyncio import get_running_loop as _get_running_loop
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from meeting_copilot_web_mvp.asr_refiner import (
    ONLINE_FINAL_RESOURCE_GUARD_ERRORS,
    ONLINE_ONLY_REFINEMENT_REASON,
    WARMING_REFINEMENT_REASON,
    RefinementResult,
    get_refiner_readiness_waiter,
    realtime_refiner_policy,
    refine_pcm_f32,
    release_refiner_for_meeting,
    retain_refiner_for_meeting,
)
from meeting_copilot_web_mvp.audio_assets import RealtimeWavAssetWriter
from meeting_copilot_web_mvp.diarization_runtime import DiarizationRuntime
from meeting_copilot_web_mvp.meeting_preparation import normalize_correction_mode
from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmFrame, NativePcmProtocolError

from .audio_recorder import AudioRecorder, RecordingSealError
from .backfill import BackfillMixin
from .boundary import BoundaryMixin
from .capture import _content_free_asr_diagnostics, _native_pcm_decoder
from .constants import ASR_READY_BUFFER_MAX_CHUNKS, _log
from .finalization import FinalizationMixin
from .helpers import (
    _blocked_recognizer_event,
    _exception_origin,
    _normalize_client_stream_event,
    _recognizer_provider_metadata,
    _should_block_recognizer,
    _uses_online_final_resource_policy,
)
from .interruption import InterruptionMixin
from .live_session_persistence import LiveSessionPersistenceMixin
from .readiness import ReadinessMixin
from .recognizer_events import RecognizerEventsMixin
from .retained_endpoint import RetainedEndpointMixin
from .sidecar_manager import get_recognizer
from .stream_input import StreamInputMixin
from .terminal_refinement import TerminalRefinementMixin
from .transcript_projection import TranscriptProjectionMixin
from .vad_segmenter import VadSegmenterMixin


@dataclass(kw_only=True, eq=False)
class WsSession(
    AudioRecorder,
    ReadinessMixin,
    BoundaryMixin,
    RecognizerEventsMixin,
    TranscriptProjectionMixin,
    VadSegmenterMixin,
    BackfillMixin,
    LiveSessionPersistenceMixin,
    TerminalRefinementMixin,
    RetainedEndpointMixin,
    FinalizationMixin,
    InterruptionMixin,
    StreamInputMixin,
    ABC,
):
    """One WebSocket, its ordered executor and its per-connection recognition state."""

    websocket: Any
    session_id: str
    asr_live_repo: Any
    provider: str
    allow_fake_fallback: bool
    audio_source: str | None
    audio_asset_data_dir: str | Path | None
    l3_normalize_enabled: bool
    correction_mode: str
    on_final_committed: Callable[[dict[str, Any]], Any] | None
    on_audio_chunk_committed: Callable[[dict[str, Any]], Any] | None
    authorize_audio_chunk_commit: Callable[[dict[str, Any]], bool] | None
    on_audio_active: Callable[[dict[str, Any]], Any] | None
    on_audio_recording_started: Callable[[dict[str, Any]], Any] | None
    on_audio_recording_sealed: Callable[[dict[str, Any]], Any] | None
    on_audio_recording_setup_failed: Callable[[], Any] | None
    audio_asset_lock: Any | None
    diarization_persistence: Any | None
    diarization_enabled: bool
    diarization_sidecar_factory: Callable[..., Any] | None
    pcm_protocol: str | None
    native_track_id: str | None
    native_capture_epoch: int | None
    emit_transport_ready: bool

    async def run(self) -> None:
        self.selected_correction_mode = normalize_correction_mode(self.correction_mode)
        self.llm_only_correction = self.selected_correction_mode == "llm_only"
        self.refiner_readiness_resource_reason: str | None = None
        self.last_refinement_reason: str | None = None
        if not await self._open_transport():
            return
        if not await self._select_recognizer():
            return
        self._init_executor()
        self._restore_transcript()
        self._init_endpoint()
        if not await self._start_recording():
            return
        await self._start_diarization()
        self._init_readiness()
        await self._run_recognizer()

    async def _open_transport(self) -> bool:
        await self.websocket.accept()
        if self.emit_transport_ready:
            # As in recording-only mode, This frame is deliberately sent
            # before recognizer construction, which may take a cold-start-sized
            # amount of time or fail independently of WebSocket transport.
            await self.websocket.send_text(
                json.dumps(
                    {
                        "event_type": "asr_transport_ready",
                        **({"supports_end_samples": True} if self.audio_asset_data_dir is not None else {}),
                        "provider": "transport",
                        "ready": True,
                    },
                    ensure_ascii=False,
                )
            )
        try:
            self.native_decoder = _native_pcm_decoder(
                pcm_protocol=self.pcm_protocol,
                native_track_id=self.native_track_id,
                native_capture_epoch=self.native_capture_epoch,
            )
        except NativePcmProtocolError as exc:
            await self.websocket.send_text(
                json.dumps(
                    {
                        "event_type": "provider_error",
                        "error_code": exc.code,
                        "message": exc.user_message,
                        "recording_saved": False,
                        "recoverable": True,
                    },
                    ensure_ascii=False,
                )
            )
            await self.websocket.close()
            return False
        return True

    async def _select_recognizer(self) -> bool:
        self.recognizer = get_recognizer(self.session_id)
        self.provider_metadata = _recognizer_provider_metadata(self.recognizer, configured_provider=self.provider)
        self.segment_snapshots = self.provider_metadata["provider"] == "sherpa_xasr_960"
        # Both protocol implementations close VAD segments through causal boundary ACKs.
        self.is_funasr_realtime = self.segment_snapshots or (
            str(getattr(self.recognizer, "provider", "")) == "funasr_realtime"
            or self.provider_metadata["provider"] == "funasr_realtime"
        )
        if _should_block_recognizer(self.provider_metadata, allow_fake_fallback=self.allow_fake_fallback):
            await self.websocket.send_text(
                json.dumps(_blocked_recognizer_event(self.provider_metadata), ensure_ascii=False)
            )
            await self.websocket.close()
            _log.warning(
                "asr.stream.blocked_unavailable_real_provider",
                session_id=self.session_id,
                provider=self.provider_metadata["provider"],
                provider_mode=self.provider_metadata["provider_mode"],
                fallback_used=self.provider_metadata["fallback_used"],
            )
            return False
        return True

    def _init_executor(self) -> None:
        # Keep blocking audio/ASR/persistence work ordered per meeting while
        # allowing the async server to continue heartbeats and other requests.
        self.session_executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix=f"meeting-stream-{self.session_id[:24]}",
        )
        self.session_executor_shutdown = False
        self.event_loop = _get_running_loop()
        self.diarization_runtime: DiarizationRuntime | None = None

    def _restore_transcript(self) -> None:
        _log.info("asr.stream.start", session_id=self.session_id)
        self.existing_record: dict[str, Any] = {}
        if self.asr_live_repo is not None:
            try:
                self.existing_record = self.asr_live_repo.get(self.session_id)
            except KeyError:
                self.existing_record = {}
        self.interrupted_backfill_state = dict(self.existing_record.get("transcript_backfill") or {})
        restored_transcript_events = self._persisted_raw_transcript_events()
        self.accumulated_finals: list[dict[str, Any]] = [
            event for event in restored_transcript_events if event["event_type"] == "final"
        ]
        self.latest_partials: dict[str, dict[str, Any]] = {
            str(event["segment_id"]): event for event in restored_transcript_events if event["event_type"] == "partial"
        }
        # Keep provenance outside the event payload.  A partial loaded from the
        # previous connection may justify a protocol-tail recovery on a silent
        # reconnect; a partial produced by this connection must not.
        self.persisted_partial_segment_ids = set(self.latest_partials)
        self.sent_partial_hint_keys: set[str] = set()
        self.sent_live_candidate_event_ids: set[str] = {
            str(event.get("id") or "")
            for event in list(self.existing_record.get("events") or [])
            if event.get("event_type") == "suggestion_candidate_event"
        }
        self.saw_empty_final = False

    def _init_endpoint(self) -> None:
        self.chunk_ms = 300
        self.endpoint_silence_ms = 0
        self.audio_active_streak_ms = 0
        self.audio_active_reported = False
        self.endpoint_final_count = max(
            len(self.accumulated_finals),
            int((self.existing_record.get("live_projection") or {}).get("total_final_count") or 0),
        )
        self.endpoint_candidate: dict[str, Any] = {}
        self.funasr_boundary_sequence = 0
        self.pending_funasr_boundary_id: str | None = None
        self.pending_funasr_boundary_started_at: float | None = None
        self.pending_funasr_boundary_attempts = 0
        self.pending_funasr_boundary_budget_exhausted = False
        self.pending_funasr_boundary_force = False
        # Raw PCM for the current VAD segment. This is the only input accepted by
        # the post-endpoint refiner; online partial text is never used as audio
        # evidence and is never concatenated into a final.
        self.segment_pcm_buffer = bytearray()
        self.segment_has_speech = False
        self.segment_voiced_ms = 0.0
        self.segment_speech_start_ms: int | None = None
        self.segment_speech_start_offset_bytes: int | None = None
        # Browser dual capture uses the sum of this track's previous WAV epochs
        # at commit. Its sibling's last final must not advance this VAD clock.
        dual = getattr(getattr(self.websocket, "state", None), "browser_dual_track", False)
        history = [] if dual else self.accumulated_finals
        self.endpoint_committed_source_text = str(history[-1].get("source_snapshot_text") if history else "")
        self.endpoint_committed_end_ms = max(
            [int(event.get("end_ms") or 0) for event in history],
            default=0,
        )
        self.stream_elapsed_ms = float(self.endpoint_committed_end_ms)

    async def _start_recording(self) -> bool:
        self.audio_asset: dict[str, Any] | None = dict(self.existing_record.get("audio") or {}) or None
        self.audio_writer: RealtimeWavAssetWriter | None = None
        if self.audio_asset_data_dir is not None:
            self.source_type = self.audio_source or "live_asr_stream"
            try:
                self.audio_writer = await self._run_blocking(self._setup_writer)
            except Exception as exc:
                await self._recording_setup_failed(exc)
                return False
        return True

    async def _recording_setup_failed(self, exc: Exception) -> None:
        if self.on_audio_recording_setup_failed is not None:
            try:
                await self._run_blocking(self.on_audio_recording_setup_failed)
            except Exception as rollback_exc:
                _log.error(
                    "asr.stream.recording_setup_rollback_failed",
                    session_id=self.session_id,
                    error_class=type(rollback_exc).__name__,
                    error_origin=_exception_origin(rollback_exc),
                )
        abort = getattr(self.recognizer, "abort", None)
        if callable(abort):
            try:
                await self._run_blocking(abort)
            except Exception as abort_exc:
                _log.warning(
                    "asr.stream.setup_abort_failed",
                    session_id=self.session_id,
                    error_class=type(abort_exc).__name__,
                )
        try:
            await self.websocket.send_text(
                json.dumps(
                    {
                        "event_type": "provider_error",
                        "error_code": "recording_resume_failed",
                        "message": "录音恢复失败，实时识别已安全停止，请稍后重试。",
                        "provider": self.provider_metadata["provider"],
                        "provider_mode": self.provider_metadata["provider_mode"],
                        "recording_saved": bool(self.audio_asset and self.audio_asset.get("saved")),
                        "recoverable": True,
                    },
                    ensure_ascii=False,
                )
            )
        except Exception:
            pass
        _log.error(
            "asr.stream.recording_setup_failed",
            session_id=self.session_id,
            error_class=type(exc).__name__,
            error_origin=_exception_origin(exc),
        )
        await self._shutdown_session_executor()
        try:
            await self.websocket.close()
        except Exception:
            pass

    async def _start_diarization(self) -> None:
        if self.diarization_enabled and (
            not self.provider_metadata["is_mock"] or self.diarization_sidecar_factory is not None
        ):
            self.diarization_runtime = DiarizationRuntime(
                self.session_id,
                persistence=self.diarization_persistence,
                sidecar_factory=self.diarization_sidecar_factory,
            )
            try:
                await self._run_blocking(self.diarization_runtime.start)
            except Exception as exc:
                # Diarization is deliberately fail-open. ASR and recording remain
                # usable even if the local speaker sidecar cannot start.
                _log.warning(
                    "asr.stream.diarization_start_failed",
                    session_id=self.session_id,
                    error_class=type(exc).__name__,
                )

    def _init_readiness(self) -> None:
        self.readiness_waiter = getattr(self.recognizer, "wait_ready", None)
        self.refiner_readiness_waiter = None
        self.refiner_readiness_cancelled = threading.Event()
        self.readiness_is_required = callable(self.readiness_waiter)
        self.readiness_event_required = (
            self.readiness_is_required or self.provider_metadata["provider"] == "sherpa_onnx_realtime"
        )
        self.pending_messages: deque[dict[str, Any]] = deque()
        self.record_on_load_failure = bool(getattr(self.recognizer, "record_on_load_failure", False))
        self.loading_samples = self.replayed_samples = 0
        self.pending_message_limit = 3000 if self.record_on_load_failure else ASR_READY_BUFFER_MAX_CHUNKS
        self.pending_asr_audio_dropped = False
        self.readiness_degradation_reasons: list[str] = []
        self.finalization_started = False
        self.last_native_frame: NativePcmFrame | None = None

    async def _run_recognizer(self) -> None:
        refiner_meeting_lease = False if self.llm_only_correction else retain_refiner_for_meeting(self.session_id)
        try:
            # Only legacy preview transports retain the explicit prewarm
            # barrier. Both managed engines admit PCM on online readiness.
            if (refiner_meeting_lease and not self.record_on_load_failure and self.is_funasr_realtime
                    and self.provider_metadata["provider_mode"] == "real"):
                self.refiner_readiness_waiter = get_refiner_readiness_waiter(self.session_id)
                if self.refiner_readiness_waiter is not None:
                    self.readiness_event_required = self.readiness_is_required = True
            ready_for_stream = await self._prepare_before_asr_ready()
        except RecordingSealError as exc:
            await self._report_failed_seal()
            await self._interrupt(exc)
            ready_for_stream = False
        except BaseException:
            if refiner_meeting_lease:
                release_refiner_for_meeting(self.session_id)
            await self._shutdown_session_executor()
            raise
        if not ready_for_stream:
            if refiner_meeting_lease:
                release_refiner_for_meeting(self.session_id)
            await self._shutdown_session_executor()
            return
        try:
            await self._record_and_stream()
        except (Exception, AsyncCancelledError) as exc:
            if isinstance(exc, RecordingSealError):
                await self._report_failed_seal()
            await self._interrupt(exc)
        finally:
            if refiner_meeting_lease:
                release_refiner_for_meeting(self.session_id)
            await self._shutdown_session_executor()

    def refine_selected_pcm(self, payload: bytes) -> RefinementResult:

        if self.llm_only_correction:
            # Do not touch the offline capability, owner, lease, or worker.
            return RefinementResult(text="", status="bypassed", reason=ONLINE_ONLY_REFINEMENT_REASON)
        result = refine_pcm_f32(payload)
        self.last_refinement_reason = result.reason
        return result

    def _selected_online_policy_final(self, refinement, text, *, acknowledged, speech_audio) -> bool:
        return _uses_online_final_resource_policy(refinement, text) and (
            not self.llm_only_correction or (acknowledged and speech_audio)
        )

    def correction_mode_metadata(self, reason: str | None = None) -> dict[str, Any]:
        fallback = reason or self.last_refinement_reason or self.refiner_readiness_resource_reason
        if not fallback and realtime_refiner_policy()["mode"] == "online_only":
            fallback = ONLINE_ONLY_REFINEMENT_REASON
        effective = (
            "llm_only"
            if self.llm_only_correction
            or fallback in ONLINE_FINAL_RESOURCE_GUARD_ERRORS
            or fallback == WARMING_REFINEMENT_REASON
            or realtime_refiner_policy()["mode"] == "online_only"
            else "local_and_llm"
        )
        return {
            "requested_correction_mode": self.selected_correction_mode,
            "effective_correction_mode": effective,
            "correction_fallback_reason": None if self.llm_only_correction else fallback,
        }

    def _boundary_diagnostics(self) -> list[dict[str, Any]]:
        snapshot = _content_free_asr_diagnostics(
            {"boundary_diagnostics": getattr(self.recognizer, "boundary_diagnostics", [])}
        )
        values = snapshot.get("boundary_diagnostics")
        return list(values) if isinstance(values, list) else []

    def _normalize_capture_event(self, event: dict[str, Any]) -> dict[str, Any]:
        normalized = _normalize_client_stream_event(
            event,
            l3_normalize_enabled=self.l3_normalize_enabled,
        )
        if normalized.get("event_type") == "final":
            normalized.update(self.correction_mode_metadata(normalized.get("refinement_reason")))
        capture_epoch = max(0, int(self.native_capture_epoch or 0))
        capture_track = str(self.native_track_id or "").strip()
        segment_id = str(normalized.get("segment_id") or "").strip()
        if capture_epoch > 0 and capture_track in {"microphone", "system_audio"} and segment_id:
            prefix = f"{capture_track}:e{capture_epoch}:"
            if not segment_id.startswith(prefix):
                normalized["segment_id"] = f"{prefix}{segment_id}"
            normalized["source_track"] = capture_track
            normalized["capture_epoch"] = capture_epoch
        return normalized

    async def _run_blocking(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        operation = functools.partial(fn, *args, **kwargs)
        future = self.event_loop.run_in_executor(self.session_executor, operation)
        return await future

    async def _shutdown_session_executor(self) -> None:

        pending = getattr(self, "_handoff_read", None)
        if pending is not None:
            self._handoff_read = None
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        if self.session_executor_shutdown:
            return
        # All stream operations are awaited in sequence. The shutdown itself
        # is still moved off the event loop so an interrupted stream cannot
        # accidentally block the server while joining a worker thread.
        await asyncio.to_thread(
            self.session_executor.shutdown,
            wait=True,
            cancel_futures=True,
        )
        self.session_executor_shutdown = True

    @abstractmethod
    async def _process_recognizer_events(self, events, *, native_frame) -> None:
        """Send recognition updates over the active transport."""

    @abstractmethod
    async def _dispatch_frame(self, msg: dict[str, Any]) -> bool:
        """Return True when the transport loop should stop."""
