"""Recording-only WebSocket fallback and session persistence."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from meeting_copilot_web_mvp.asr_live_events import ASR_LIVE_SOURCE, ASR_LIVE_TRACE_KIND, build_asr_live_events
from meeting_copilot_web_mvp.audio_assets import Float32PcmPayloadError
from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmProtocolError

from .audio_recorder import AudioRecorder, RecordingSealError
from .capture_receipt import end_receipt
from .capture import _native_pcm_event_identity
from .capture import _decode_native_pcm_payload, _native_pcm_decoder
from .constants import _log
from .helpers import _dedupe_values, _exception_origin


async def reject_recording_stream(
    websocket,
    *,
    degradation_level: int,
    reason: str,
) -> None:
    await websocket.accept()
    await websocket.send_text(
        json.dumps(
            {
                "event_type": "provider_error",
                "error_code": "recording_unavailable",
                "message": "录音当前不可用，请检查麦克风权限、音频设备或本地服务后重试。",
                "degradation_level": degradation_level,
                "reason": reason,
            },
            ensure_ascii=False,
        )
    )
    await websocket.close()


async def handle_recording_only_stream(
    websocket,
    session_id: str,
    *,
    asr_live_repo,
    audio_source: str | None,
    audio_asset_data_dir: str | Path | None,
    degradation_reason: str,
    on_audio_chunk_committed: Callable[[dict[str, Any]], Any] | None = None,
    authorize_audio_chunk_commit: Callable[[dict[str, Any]], bool] | None = None,
    on_audio_recording_started: Callable[[dict[str, Any]], Any] | None = None,
    on_audio_recording_sealed: Callable[[dict[str, Any]], Any] | None = None,
    on_audio_recording_setup_failed: Callable[[], Any] | None = None,
    audio_asset_lock: Any | None = None,
    pcm_protocol: str | None = None,
    native_track_id: str | None = None,
    native_capture_epoch: int | None = None,
    emit_transport_ready: bool = False,
) -> None:

    session = RecordingOnlySession(
        websocket=websocket,
        session_id=session_id,
        asr_live_repo=asr_live_repo,
        audio_source=audio_source,
        audio_asset_data_dir=audio_asset_data_dir,
        degradation_reason=degradation_reason,
        on_audio_chunk_committed=on_audio_chunk_committed,
        authorize_audio_chunk_commit=authorize_audio_chunk_commit,
        on_audio_recording_started=on_audio_recording_started,
        on_audio_recording_sealed=on_audio_recording_sealed,
        on_audio_recording_setup_failed=on_audio_recording_setup_failed,
        audio_asset_lock=audio_asset_lock,
        pcm_protocol=pcm_protocol,
        native_track_id=native_track_id,
        native_capture_epoch=native_capture_epoch,
        emit_transport_ready=emit_transport_ready,
    )
    await session.run()


@dataclass(kw_only=True, eq=False)
class RecordingOnlySession(AudioRecorder):
    websocket: Any
    session_id: str
    asr_live_repo: Any
    audio_source: str | None
    audio_asset_data_dir: str | Path | None
    degradation_reason: str
    on_audio_chunk_committed: Callable[[dict[str, Any]], Any] | None
    authorize_audio_chunk_commit: Callable[[dict[str, Any]], bool] | None
    on_audio_recording_started: Callable[[dict[str, Any]], Any] | None
    on_audio_recording_sealed: Callable[[dict[str, Any]], Any] | None
    on_audio_recording_setup_failed: Callable[[], Any] | None
    audio_asset_lock: Any | None
    pcm_protocol: str | None
    native_track_id: str | None
    native_capture_epoch: int | None
    emit_transport_ready: bool

    async def run(self) -> None:
        await self.websocket.accept()
        if self.emit_transport_ready:
            # The browser can observe a close before its WebSocket `open` callback
            # when the recognizer fails during startup. Make transport acceptance
            # explicit so the UI can preserve the recording and surface the real
            # provider error instead of rolling the meeting back as a handshake
            # failure.
            await self.websocket.send_text(
                json.dumps(
                    {
                        "event_type": "asr_transport_ready",
                        "supports_end_samples": True,
                        "provider": "recording_only",
                        "ready": True,
                    },
                    ensure_ascii=False,
                )
            )
        if self.audio_asset_data_dir is None:
            await self.websocket.send_text(
                json.dumps(
                    {
                        "event_type": "provider_error",
                        "error_code": "recording_storage_unavailable",
                        "message": "录音存储目录未配置，当前不能进入仅录音模式。",
                        "degradation_level": 3,
                    },
                    ensure_ascii=False,
                )
            )
            await self.websocket.close()
            return
        if not await self._prepare_writer():
            return
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "recording_only",
                    "message": "实时识别暂不可用，本次会议将继续保留录音。",
                    "degradation_level": 3,
                },
                ensure_ascii=False,
            )
        )
        await self._consume()

    async def _prepare_writer(self) -> bool:
        self.source_type = self.audio_source or "live_asr_stream"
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
        try:
            self.writer = await asyncio.to_thread(self._setup_writer)
        except Exception as exc:
            await self._setup_failed(exc)
            return False
        return True

    async def _setup_failed(self, exc: Exception) -> None:
        if self.on_audio_recording_setup_failed is not None:
            try:
                await asyncio.to_thread(self.on_audio_recording_setup_failed)
            except Exception as rollback_exc:
                _log.error(
                    "asr.recording_only.setup_rollback_failed",
                    session_id=self.session_id,
                    error_class=type(rollback_exc).__name__,
                    error_origin=_exception_origin(rollback_exc),
                )
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "provider_error",
                    "error_code": "recording_resume_failed",
                    "message": "录音恢复失败，请稍后重试。",
                    "recording_saved": False,
                    "recoverable": True,
                },
                ensure_ascii=False,
            )
        )
        _log.error(
            "asr.recording_only.recording_setup_failed",
            session_id=self.session_id,
            error_class=type(exc).__name__,
            error_origin=_exception_origin(exc),
        )
        await self.websocket.close()

    def persist(
        self,
        audio_asset: dict[str, Any],
        *,
        interrupted: bool,
        extra_reasons: tuple[str, ...] = (),
    ) -> None:
        reasons = [self.degradation_reason, *extra_reasons]
        if interrupted:
            reasons.append("stream_interrupted")
        streaming_events = (
            []
            if interrupted
            else [
                {
                    "event_type": "end_of_stream",
                    "end_ms": int(audio_asset.get("duration_ms") or 0),
                    "received_at_ms": int(audio_asset.get("duration_ms") or 0),
                }
            ]
        )
        live_events = build_asr_live_events(
            session_id=self.session_id,
            provider="recording_only_local_audio",
            streaming_events=streaming_events,
            is_mock=False,
        )
        base_record = {
            "session_id": self.session_id,
            "provider": "recording_only_local_audio",
            "provider_mode": "recording_only",
            "is_mock": False,
            "asr_fallback_used": False,
            "degradation_reasons": reasons,
            "audio_source": self.audio_source,
            "input_source": self.audio_source,
            "audio": audio_asset,
            "source": ASR_LIVE_SOURCE,
            "trace_kind": ASR_LIVE_TRACE_KIND,
            "events": live_events,
            "last_activity_at_epoch_ms": time.time_ns() // 1_000_000,
        }
        self._save_record(base_record, reasons)

    def _save_record(self, base_record: dict[str, Any], reasons: list[str]) -> None:
        try:
            self.asr_live_repo.get(self.session_id)
        except KeyError:
            self.asr_live_repo.create(base_record)
        else:
            self.asr_live_repo.update(
                self.session_id,
                lambda existing: {
                    **existing,
                    **base_record,
                    "degradation_reasons": _dedupe_values(
                        [
                            *list(existing.get("degradation_reasons") or []),
                            *reasons,
                        ]
                    ),
                    "suggestion_cards": list(existing.get("suggestion_cards") or []),
                    "approach_cards": list(existing.get("approach_cards") or []),
                    "minutes": dict(existing.get("minutes") or {}),
                },
            )

    def seal_audio(self, *, interrupted: bool) -> dict[str, Any]:
        return self._seal_writer(self.writer, interrupted)

    async def _consume(self) -> None:
        audio_asset: dict[str, Any] | None = None
        try:
            while True:
                message = self.receipt.decode_end(await self.websocket.receive())
                if message.get("type") == "websocket.disconnect":
                    raise ConnectionError("recording disconnected")
                if message.get("bytes") is not None:
                    pcm_payload, _native_frame = _decode_native_pcm_payload(
                        message["bytes"],
                        decoder=self.native_decoder,
                    )
                    self.receipt.accept(pcm_payload, _native_frame)
                    await asyncio.to_thread(
                        self.writer.write_float32_pcm, pcm_payload,
                        source_frame=_native_pcm_event_identity(_native_frame) or None,
                    )
                    if self.emit_transport_ready:
                        await self.receipt.progress(self.websocket)
                elif message.get("text") == "END":
                    audio_asset = self.seal_audio(interrupted=False)
                    self.persist(audio_asset, interrupted=False)
                    await self.websocket.send_text(json.dumps({
                        "event_type": "end_of_stream", **end_receipt(audio_asset),
                    }))
                    await self.websocket.close()
                    return
        except RecordingSealError:
            await self._report_failed_seal()
            await self.websocket.close()
        except Float32PcmPayloadError as exc:
            await self._invalid_payload(exc, audio_asset)
        except Exception as exc:
            try:
                if audio_asset is None:
                    audio_asset = self.seal_audio(interrupted=True)
                    self.persist(audio_asset, interrupted=True)
            except Exception as persist_exc:
                self.writer.discard()
                _log.warning(
                    "asr.recording_only.persist_failed",
                    session_id=self.session_id,
                    error=str(persist_exc),
                )
            _log.warning("asr.recording_only.aborted", session_id=self.session_id, error=str(exc))
            try:
                await self.websocket.close()
            except Exception:
                pass

    async def _invalid_payload(self, exc: Float32PcmPayloadError, audio_asset: dict[str, Any] | None) -> None:
        try:
            audio_asset = self.seal_audio(interrupted=True)
            self.persist(audio_asset, interrupted=True, extra_reasons=(exc.code,))
        except Exception as persist_exc:
            self.writer.discard()
            _log.warning(
                "asr.recording_only.persist_failed",
                session_id=self.session_id,
                error=str(persist_exc),
            )
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "provider_error",
                    "error_code": exc.code,
                    "message": exc.user_message,
                    "provider": "recording_only_local_audio",
                    "provider_mode": "recording_only",
                    "recording_saved": False, **end_receipt(audio_asset),
                    "recoverable": True,
                },
                ensure_ascii=False,
            )
        )
        _log.warning(
            "asr.recording_only.invalid_audio_payload",
            session_id=self.session_id,
            error_code=exc.code,
        )
        try:
            await self.websocket.close()
        except Exception:
            pass
