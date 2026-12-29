from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from typing import Any

from fastapi import WebSocket

from meeting_copilot_web_mvp import asr_stream
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller
from meeting_copilot_web_mvp.storage_governance import UnsafeManagedPathError, preflight_meeting_storage

from .app_constants import _log


class _CaptureLease:
    capture_started: bool
    capture_recording: dict[str, Any] | None
    capture_source_type: str


class _CaptureTransportOptions:
    audio_source: str | None
    pcm_protocol: str | None
    native_track_id: str | None
    native_capture_epoch: int
    emit_transport_ready: bool
    selected_correction_mode: str
    l3_normalize_enabled: bool
    capture_lease_owner: str


class MeetingCaptureStreamMixin:
    async def asr_stream_ws(self, websocket: WebSocket, session_id: str):
        transport = _CaptureTransportOptions()
        if not await self._check_capture_notice(session_id, websocket):
            return
        self._register_capture_task(transport, session_id)
        transport.audio_source = str(websocket.query_params.get("audio_source") or "").strip() or None
        transport.pcm_protocol = str(websocket.query_params.get("pcm_protocol") or "").strip() or None
        transport.native_track_id = self._transcript_source_track(transport.audio_source)
        try:
            transport.native_capture_epoch = int(websocket.query_params.get("capture_epoch") or 0)
        except (TypeError, ValueError):
            transport.native_capture_epoch = -1
        transport.emit_transport_ready = websocket.query_params.get("transport_handshake") == "1"
        native_source = str(transport.audio_source or "").strip().lower() in {
            "tauri_native_mic",
            "native_microphone_streaming",
            "tauri_system_audio",
            "macos_system_audio",
        }
        if not await self._check_capture_pcm_identity(native_source, transport, websocket):
            return
        if not await self._check_capture_storage(websocket):
            return
        transport.l3_normalize_enabled = bool(self._current_settings()["asr"]["l3_normalize_enabled"])
        degradation = get_degradation_controller()
        if not degradation.can_record_audio():
            await asr_stream.reject_recording_stream(
                websocket,
                degradation_level=degradation.level,
                reason=degradation.reason,
            )
            return
        await self._run_capture_with_lease(transport, session_id, websocket, degradation)

    async def _check_capture_notice(self, session_id, websocket):
        if self.v2_persistence is not None and self.v2_persistence.meeting_exists(session_id):
            preparation = (
                self.meeting_preparation_store.get(session_id) if self.meeting_preparation_store is not None else None
            )
            if preparation is None or not preparation.notice_acknowledged:
                await websocket.accept()
                await websocket.send_text(
                    json.dumps(
                        {
                            "event_type": "provider_error",
                            "error_code": "recording_notice_required",
                            "message": "开始录音前需要确认录音告知。",
                            "recoverable": True,
                            "recording_saved": False,
                        },
                        ensure_ascii=False,
                    )
                )
                await websocket.close(
                    code=1008,
                    reason="recording notice acknowledgement required",
                )
                return False
            if preparation.input_source == "dual_track" and websocket.query_params.get("audio_source") in {
                "browser_live_mic", "system_audio",
            }:
                # A shared meeting projection cannot supply an individual track's clock.
                websocket.state.browser_dual_track = True
        return True

    async def _check_capture_pcm_identity(self, native_source, transport, websocket):
        if native_source:
            if (
                transport.pcm_protocol != asr_stream.NATIVE_PCM_PROTOCOL_NAME
                or transport.native_track_id not in {"microphone", "system_audio"}
                or transport.native_capture_epoch <= 0
            ):
                await websocket.accept()
                await websocket.send_text(
                    json.dumps(
                        {
                            "event_type": "provider_error",
                            "error_code": "native_pcm_identity_invalid",
                            "message": "本地音频协议或采集批次无效，请重新启动客户端后开始会议。",
                            "recording_saved": False,
                            "recoverable": True,
                        },
                        ensure_ascii=False,
                    )
                )
                await websocket.close(code=1008, reason="native PCM identity required")
                return False
        elif transport.pcm_protocol is not None:
            await websocket.accept()
            await websocket.send_text(
                json.dumps(
                    {
                        "event_type": "provider_error",
                        "error_code": "native_pcm_source_invalid",
                        "message": "本地音频协议只能用于桌面原生音频轨道。",
                        "recording_saved": False,
                        "recoverable": True,
                    },
                    ensure_ascii=False,
                )
            )
            await websocket.close(code=1008, reason="native PCM source required")
            return False
        return True

    async def _check_capture_storage(self, websocket):
        if self.data_dir_path is not None:
            try:
                storage_preflight = preflight_meeting_storage(
                    data_dir=self.data_dir_path,
                    expected_duration_seconds=float(websocket.query_params.get("expected_duration_seconds") or 3_600),
                    track_count=1,
                )
            except (UnsafeManagedPathError, ValueError) as exc:
                await asr_stream.reject_recording_stream(
                    websocket,
                    degradation_level=3,
                    reason=f"storage_preflight_failed:{type(exc).__name__}",
                )
                return False
            if not storage_preflight.allowed:
                await asr_stream.reject_recording_stream(
                    websocket,
                    degradation_level=3,
                    reason=storage_preflight.reason_code,
                )
                return False
        return True

    def _register_capture_task(self, transport, session_id):
        route_task = asyncio.current_task()
        with self.live_profile_guard:
            transport.selected_correction_mode = self._meeting_correction_mode(session_id)
            if route_task is not None:
                self.active_v2_capture_tasks.setdefault(session_id, set()).add(route_task)
        if route_task is not None:

            def unregister_capture_task(completed_task: asyncio.Task[Any]) -> None:
                tasks = self.active_v2_capture_tasks.get(session_id)
                if tasks is None:
                    return
                tasks.discard(completed_task)
                if not tasks:
                    self.active_v2_capture_tasks.pop(session_id, None)

            route_task.add_done_callback(unregister_capture_task)

    def _capture_start_callback(self, capture, session_id, transport, *, epoch_relative=False):
        def begin_capture(metadata: dict[str, Any]) -> None:

            capture.capture_source_type = str(metadata.get("source_type") or capture.capture_source_type)
            capture.capture_recording = self._begin_v2_recording(
                session_id,
                metadata,
                lease_owner=transport.capture_lease_owner,
            )
            if capture.capture_recording is not None:
                capture.capture_recording["timeline_offset_ms"] = self._recording_timeline_offset_ms(
                    session_id,
                    track=str(capture.capture_recording.get("track") or ""),
                    epoch=int(capture.capture_recording.get("epoch") or 0),
                )
                if not epoch_relative:
                    capture.capture_recording["previous_transcript_end_ms"] = self._latest_track_transcript_end_ms(
                        session_id,
                        str(capture.capture_recording.get("track") or ""),
                    )
            capture.capture_started = True

        return begin_capture

    def _capture_abort_callback(self, capture, session_id, transport):
        def abort_capture_setup() -> None:

            recording = capture.capture_recording
            if self.v2_persistence is None or recording is None:
                capture.capture_started = False
                capture.capture_recording = None
                return
            self.v2_persistence.abort_recording_setup(
                meeting_id=session_id,
                track=str(recording["track"]),
                epoch=int(recording["epoch"]),
                lease_owner=transport.capture_lease_owner,
                capture_generation=int(recording["capture_generation"]),
                now_ms=time.time_ns() // 1_000_000,
            )
            capture.capture_started = False
            capture.capture_recording = None

        return abort_capture_setup

    def _capture_seal_callback(self, capture, session_id, transport):
        def seal_capture(metadata: dict[str, Any]) -> dict[str, Any] | None:
            """Stop lease heartbeats before sealing the terminal recording row.

            The audio writer is sealed in a worker thread while the heartbeat
            task remains on the websocket event loop. Marking the capture
            inactive first closes the small race where a heartbeat wakes after
            a successful END seal and mistakes the already-released lease for
            an active capture failure. Keep ``capture_recording`` intact so
            later transcript commits retain the epoch/timeline metadata.
            """

            capture.capture_started = False
            return self._seal_v2_recording(
                session_id,
                metadata,
                lease_owner=transport.capture_lease_owner,
            )

        return seal_capture

    def _start_capture_heartbeat(self, capture, session_id, transport, websocket):
        async def heartbeat_capture() -> None:
            while True:
                await asyncio.sleep(self.recording_capture_lease_ms / 3 / 1_000)
                if not capture.capture_started:
                    continue
                renewed = await asyncio.to_thread(
                    self._heartbeat_v2_recording,
                    session_id,
                    source_type=capture.capture_source_type,
                    lease_owner=transport.capture_lease_owner,
                    track_id=(
                        str(capture.capture_recording.get("track"))
                        if capture.capture_recording
                        else transport.native_track_id
                    ),
                    epoch=(
                        int(capture.capture_recording.get("epoch") or 0)
                        if capture.capture_recording
                        else int(transport.native_capture_epoch or 0)
                    ),
                )
                # END seals the recording in a worker thread. That callback
                # can finish while this heartbeat is in flight; the false
                # result then describes a terminal row, not a lost lease.
                if not capture.capture_started:
                    return
                if not renewed:
                    _log.error(
                        "meeting.recording.capture_lease_lost",
                        session_id=session_id,
                    )
                    try:
                        await websocket.close(
                            code=1011,
                            reason="recording capture lease lost",
                        )
                    except Exception:
                        pass
                    return

        heartbeat_task = asyncio.create_task(
            heartbeat_capture(),
            name=f"recording-capture-heartbeat-{session_id}",
        )
        return heartbeat_task

    def _mark_input_on_first_frame(self, websocket, session_id):
        original_receive = websocket.receive

        async def receive_with_input_boundary() -> dict[str, Any]:
            message = await original_receive()
            if message.get("type") == "websocket.receive" and message.get("bytes"):
                # This is earlier than chunk persistence and speech detection;
                # even silent audio fixes the meeting's selected engine.
                with self.live_profile_guard:
                    self.capture_input_meetings.add(session_id)
            return message

        websocket.receive = receive_with_input_boundary

    def _recording_callbacks(self, session_id, transport, begin_capture, abort_capture_setup, seal_capture):
        common_recording_callbacks = {
            "on_audio_chunk_committed": lambda chunk: self._record_v2_audio_chunk(
                session_id,
                chunk,
                lease_owner=transport.capture_lease_owner,
            ),
            "authorize_audio_chunk_commit": lambda chunk: self._authorize_v2_audio_chunk(
                session_id,
                chunk,
                lease_owner=transport.capture_lease_owner,
            ),
            "on_audio_recording_started": begin_capture,
            "on_audio_recording_setup_failed": abort_capture_setup,
            "on_audio_recording_sealed": seal_capture,
            "audio_asset_lock": self._recording_asset_lock(session_id),
        }
        return common_recording_callbacks

    async def _recognize_capture_stream(
        self,
        websocket,
        session_id,
        transport,
        capture,
        common_recording_callbacks,
    ):
        await asr_stream.handle_stream(
            websocket,
            session_id,
            asr_live_repo=self.asr_live_repo,
            allow_fake_fallback=self.allow_fake_asr_fallback,
            audio_source=transport.audio_source,
            audio_asset_data_dir=self.data_dir_path,
            l3_normalize_enabled=transport.l3_normalize_enabled,
            correction_mode=transport.selected_correction_mode,
            on_final_committed=lambda event: self._commit_v2_final(
                session_id,
                {
                    **event,
                    "source_track": self._transcript_source_track(transport.audio_source),
                    "capture_epoch": int(
                        (capture.capture_recording or {}).get("epoch") or transport.native_capture_epoch or 0
                    ),
                    "timeline_offset_ms": int(
                        self._capture_event_timeline_adjustment_ms(event, capture.capture_recording)
                    ),
                    "use_source_segment_namespace": (
                        self._uses_source_segment_namespace(transport.audio_source)
                        or int((capture.capture_recording or {}).get("epoch") or transport.native_capture_epoch or 0)
                        > 0
                    ),
                },
            ),
            on_audio_active=lambda observation: self._record_audio_active(
                session_id,
                observation,
            ),
            diarization_persistence=self.v2_persistence,
            diarization_enabled=self.v2_persistence is not None and (
                transport.selected_correction_mode != "llm_only"
                or os.getenv("MEETING_COPILOT_LIVE_DIARIZATION") == "1"
            ),
            pcm_protocol=transport.pcm_protocol,
            native_track_id=transport.native_track_id,
            native_capture_epoch=transport.native_capture_epoch,
            emit_transport_ready=transport.emit_transport_ready,
            **common_recording_callbacks,
        )

    async def _serve_capture_stream(
        self,
        session_id,
        transport,
        begin_capture,
        abort_capture_setup,
        seal_capture,
        degradation,
        websocket,
        capture,
    ):
        common_recording_callbacks = self._recording_callbacks(
            session_id,
            transport,
            begin_capture,
            abort_capture_setup,
            seal_capture,
        )
        if not degradation.can_run_asr():
            await asr_stream.handle_recording_only_stream(
                websocket,
                session_id,
                asr_live_repo=self.asr_live_repo,
                audio_source=transport.audio_source,
                audio_asset_data_dir=self.data_dir_path,
                degradation_reason="degradation_level_3_recording_only",
                pcm_protocol=transport.pcm_protocol,
                native_track_id=transport.native_track_id,
                native_capture_epoch=transport.native_capture_epoch,
                emit_transport_ready=transport.emit_transport_ready,
                **common_recording_callbacks,
            )
            return
        with self.engines.capture():
            await self._recognize_capture_stream(websocket, session_id, transport, capture, common_recording_callbacks)

    async def _run_capture_with_lease(self, transport, session_id, websocket, degradation):
        transport.capture_lease_owner = f"capture:{uuid.uuid4().hex}"
        capture = _CaptureLease()
        capture.capture_source_type = transport.audio_source or "live_asr_stream"
        capture.capture_started = False
        capture.capture_recording: dict[str, Any] | None = None

        state = getattr(websocket, "state", None)
        begin_capture = self._capture_start_callback(
            capture, session_id, transport, epoch_relative=getattr(state, "browser_dual_track", False),
        )

        abort_capture_setup = self._capture_abort_callback(capture, session_id, transport)

        seal_capture = self._capture_seal_callback(capture, session_id, transport)

        heartbeat_task = self._start_capture_heartbeat(capture, session_id, transport, websocket)
        self._mark_input_on_first_frame(websocket, session_id)
        try:
            await self._serve_capture_stream(
                session_id,
                transport,
                begin_capture,
                abort_capture_setup,
                seal_capture,
                degradation,
                websocket,
                capture,
            )
        finally:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
