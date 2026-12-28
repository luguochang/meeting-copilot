"""ASR preparation, ordered input buffering and terminal readiness events."""
from __future__ import annotations

import asyncio
from asyncio import CancelledError as AsyncCancelledError
import json
import time
from typing import Any

from meeting_copilot_web_mvp.asr_refiner import refiner_resource_refusal_for_meeting
from meeting_copilot_web_mvp.audio_assets import Float32PcmPayloadError
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller
from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmProtocolError

from .capture import _decode_native_pcm_payload, _native_pcm_event_identity
from .capture_receipt import end_receipt
from .constants import ASR_READY_TIMEOUT_S, STREAM_FLUSH_COMMAND, _log


from .loading_capture import LoadingCaptureMixin


class ReadinessMixin(LoadingCaptureMixin):
    def _decode_stream_message(self, message: dict[str, Any]) -> dict[str, Any]:
        if message.get("text") and getattr(self, "receipt", None) is not None:
            return self.receipt.decode_end(message)
        pcm_envelope = message.get("bytes")
        if pcm_envelope is None or message.get("_native_pcm_decoded"):
            return message
        pcm_payload, native_frame = _decode_native_pcm_payload(
            pcm_envelope,
            decoder=self.native_decoder,
        )
        if native_frame is not None:
            self.last_native_frame = native_frame
        return {
            **message,
            "bytes": pcm_payload,
            "_native_pcm_decoded": True,
            "_native_pcm_frame": native_frame,
        }

    async def _persist_terminal_readiness_stream(self, reasons: list[str]) -> None:
        await self._run_blocking(self._close_audio_writer)
        if self.asr_live_repo is None:
            return
        end_ms = int((self.audio_asset or {}).get("duration_ms") or 0)
        try:
            await self._run_blocking(
                self._upsert_live_session,
                [
                    {
                        "event_type": "end_of_stream",
                        "end_ms": end_ms,
                        "received_at_ms": end_ms,
                    }
                ],
                reasons,
            )
        except Exception as exc:
            _log.warning(
                "asr.stream.readiness_terminal_persist_failed",
                session_id=self.session_id,
                error=str(exc),
            )

    async def _finish_diarization(self) -> None:
        if self.diarization_runtime is None:
            return
        try:
            await self._run_blocking(self.diarization_runtime.finish)
        except Exception as exc:
            _log.warning(
                "asr.stream.diarization_finish_failed",
                session_id=self.session_id,
                error_class=type(exc).__name__,
            )

    async def _abort_diarization(self) -> None:
        if self.diarization_runtime is None:
            return
        try:
            await self._run_blocking(self.diarization_runtime.abort)
        except Exception as exc:
            _log.warning(
                "asr.stream.diarization_abort_failed",
                session_id=self.session_id,
                error_class=type(exc).__name__,
            )

    async def _cancel_readiness_task(self, readiness_task: asyncio.Task[Any] | None) -> None:
        self.refiner_readiness_cancelled.set()
        if readiness_task is None or readiness_task.done():
            return
        readiness_task.cancel()
        try:
            await readiness_task
        except AsyncCancelledError:
            pass
        except Exception:
            pass

    async def _abort_before_readiness_terminal(self, readiness_task: asyncio.Task[Any] | None) -> None:
        abort = getattr(self.recognizer, "abort", None)
        if callable(abort):
            try:
                # Abort directly so a recognizer waiting in a worker thread can
                # release that thread before the readiness task is cancelled.
                await asyncio.to_thread(abort)
            except Exception as exc:
                _log.warning(
                    "asr.stream.ready_abort_failed",
                    session_id=self.session_id,
                    error=str(exc),
                )
        await self._cancel_readiness_task(readiness_task)

    def _mark_real_asr_ready_healthy(self) -> None:
        if self.provider_metadata["is_mock"] or self.provider_metadata["provider_mode"] != "real":
            return
        try:
            get_degradation_controller().recover("asr_ready")
        except Exception as exc:
            _log.warning(
                "asr.stream.ready_recovery_failed",
                session_id=self.session_id,
                error=str(exc),
            )

    async def _finish_before_readiness(
        self,
        readiness_task: asyncio.Task[Any] | None,
        *,
        error_code: str,
        message: str,
        reason: str,
    ) -> bool:
        await self._abort_before_readiness_terminal(readiness_task)
        await self._abort_diarization()
        reasons = self._current_degradation_reasons()
        reasons.append(reason)
        if self.pending_asr_audio_dropped:
            reasons.append("asr_ready_buffer_overflow")
        try:
            await self._persist_terminal_readiness_stream(self._dedupe(reasons))
        except Exception as exc:
            _log.warning(
                "asr.stream.readiness_terminal_audio_persist_failed",
                session_id=self.session_id,
                error=str(exc),
            )
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "provider_error",
                    "error_code": error_code,
                    "message": message,
                    "provider": self.provider_metadata["provider"],
                    "provider_mode": self.provider_metadata["provider_mode"],
                    "degradation_reasons": self._dedupe(reasons),
                    "recording_saved": bool(self.audio_asset and self.audio_asset.get("saved")),
                    **(end_receipt(self.audio_asset) if self.record_on_load_failure else {}),
                },
                ensure_ascii=False,
            )
        )
        await self.websocket.close()
        return False

    async def _finish_invalid_audio_payload(self, exc: Float32PcmPayloadError) -> bool:
        reasons = self._dedupe([*self._current_degradation_reasons(), exc.code])
        await self._abort_diarization()
        try:
            await self._run_blocking(self._close_audio_writer, interrupted=True)
        except Exception as persist_exc:
            _log.warning(
                "asr.stream.invalid_audio_payload_persist_failed",
                session_id=self.session_id,
                error=str(persist_exc),
            )
        if self.asr_live_repo is not None:
            try:
                await self._run_blocking(
                    self._upsert_live_session,
                    self._current_session_streaming_events(),
                    reasons,
                )
            except Exception as persist_exc:
                _log.warning(
                    "asr.stream.invalid_audio_payload_state_failed",
                    session_id=self.session_id,
                    error=str(persist_exc),
                )
        _log.warning(
            "asr.stream.invalid_audio_payload",
            session_id=self.session_id,
            error_code=exc.code,
        )
        # Complete all ordered persistence/sidecar work before exposing the
        # terminal frame. Otherwise a client that closes immediately after
        # reading the error can cancel the ASGI task during executor teardown.
        await self._shutdown_session_executor()
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "provider_error",
                    "error_code": exc.code,
                    "message": exc.user_message,
                    "provider": self.provider_metadata["provider"],
                    "provider_mode": self.provider_metadata["provider_mode"],
                    "degradation_reasons": reasons,
                    "recording_saved": bool(self.audio_asset and self.audio_asset.get("saved")),
                    **(end_receipt(self.audio_asset) if self.record_on_load_failure else {}),
                    "recoverable": True,
                },
                ensure_ascii=False,
            )
        )
        await self.websocket.close()
        return False

    async def _prepare_before_asr_ready(self) -> bool:
        if not self.readiness_event_required:
            return True
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "asr_starting",
                    "supports_end_samples": self.audio_writer is not None,
                    "provider": self.provider_metadata["provider"],
                    "ready": False,
                    "message": "正在准备实时识别，请稍候。",
                },
                ensure_ascii=False,
            )
        )
        if not self.readiness_is_required:
            return await self._announce_immediate_readiness()

        ready_started_at = time.monotonic()
        readiness_task = asyncio.create_task(
            asyncio.to_thread(self._wait_for_stream_ready, ready_started_at)
        )
        receive_task = None
        try:
            while True:
                receive_task = asyncio.create_task(self.websocket.receive())
                done, _pending = await asyncio.wait(
                    {readiness_task, receive_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if receive_task in done:
                    terminal = await self._receive_during_readiness(receive_task, readiness_task)
                    if terminal is not None:
                        return terminal
                    if not readiness_task.done():
                        continue

                if receive_task not in done:
                    # Do not cancel an ASGI read at handoff. The transport may
                    # have dequeued the first PCM frame before returning it.
                    self._handoff_read = receive_task
                    receive_task = None
                return await self._finish_readiness_check(readiness_task, ready_started_at)
        except AsyncCancelledError:
            await self._abort_before_readiness_terminal(readiness_task)
            await self._abort_diarization()
            reasons = [*self._current_degradation_reasons(), "stream_interrupted"]
            if self.pending_asr_audio_dropped:
                reasons.append("asr_ready_buffer_overflow")
            await self._persist_terminal_readiness_stream(self._dedupe(reasons))
            raise
        finally:
            if receive_task is not None and not receive_task.done():
                receive_task.cancel()
                await asyncio.gather(receive_task, return_exceptions=True)

    async def _announce_immediate_readiness(self) -> bool:
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "asr_ready",
                    "supports_end_samples": self.audio_writer is not None,
                    "provider": self.provider_metadata["provider"],
                    "ready": True,
                    "ready_latency_ms": 0.0,
                    "message": "实时识别已就绪。",
                    **self.correction_mode_metadata(),
                    **({"offline_refinement_ready": False,
                        "offline_refinement_reason": "meeting_llm_only"} if self.llm_only_correction else {}),
                },
                ensure_ascii=False,
            )
        )
        self._mark_real_asr_ready_healthy()
        return True

    def _wait_for_stream_ready(self, ready_started_at: float) -> bool:
        deadline = ready_started_at + ASR_READY_TIMEOUT_S
        if callable(self.readiness_waiter) and not self.readiness_waiter(max(0.0, deadline - time.monotonic())):
            return False
        if self.refiner_readiness_cancelled.is_set():
            return False
        if self.refiner_readiness_waiter is not None:
            offline_ready = self.refiner_readiness_waiter(
                max(0.0, deadline - time.monotonic()), self.refiner_readiness_cancelled,
            )
            if offline_ready:
                return True
            if self.refiner_readiness_cancelled.is_set() or time.monotonic() >= deadline:
                return False
            # The online recognizer really became ready above. Continue
            # only across an observed resource refusal of this retained
            # offline owner; a timeout/False alone cannot authorize it.
            self.refiner_readiness_resource_reason = refiner_resource_refusal_for_meeting(self.session_id)
            return self.refiner_readiness_resource_reason is not None
        return True

    async def _receive_during_readiness(
        self, receive_task: asyncio.Task[Any], readiness_task: asyncio.Task[Any],
    ) -> bool | None:
        try:
            message = self._decode_stream_message(receive_task.result())
        except NativePcmProtocolError as exc:
            await self._abort_before_readiness_terminal(readiness_task)
            return await self._finish_invalid_audio_payload(exc)
        except Exception as exc:
            await self._finish_before_readiness(
                readiness_task,
                error_code="stream_interrupted",
                message="实时识别未就绪，会议录音已保留但本次转写被中断。",
                reason="stream_interrupted",
            )
            _log.warning(
                "asr.stream.ready_receive_failed",
                session_id=self.session_id,
                error=str(exc),
            )
            return False
        pcm_payload = message.get("bytes")
        if pcm_payload is not None:
            try:
                audio_activity = self._observe_audio_activity(pcm_payload)
            except Float32PcmPayloadError as exc:
                await self._abort_before_readiness_terminal(readiness_task)
                return await self._finish_invalid_audio_payload(exc)
            await self._buffer_readiness_pcm(message, pcm_payload, audio_activity)
            if self.pending_asr_audio_dropped and self.record_on_load_failure:
                return await self._record_pending(readiness_task, "asr_ready_buffer_overflow")
            if not readiness_task.done():
                return None
        if message.get("text") == "END":
            return await self._stop_during_load(message, readiness_task)
        if message.get("text") == STREAM_FLUSH_COMMAND:
            if len(self.pending_messages) >= self.pending_message_limit and self.record_on_load_failure:
                return await self._record_pending(readiness_task, "asr_ready_buffer_overflow")
            # Pause is a non-terminal utterance boundary. Preserve it
            # behind any PCM buffered during model warm-up so the same
            # authoritative refinement path runs once readiness wins.
            self.pending_messages.append({"text": STREAM_FLUSH_COMMAND})
        return None

    async def _buffer_readiness_pcm(
        self, message: dict[str, Any], pcm_payload: bytes,
        audio_activity: dict[str, Any] | None,
    ) -> None:
        if audio_activity is not None:
            audio_activity.update(
                _native_pcm_event_identity(message.get("_native_pcm_frame"))
            )
        if audio_activity is not None and self.on_audio_active is not None:
            await self._run_blocking(self.on_audio_active, audio_activity)
        await self._run_blocking(
            self._record_audio_payload,
            pcm_payload,
            native_frame=message.get("_native_pcm_frame"),
        )
        if self.audio_writer is not None and self.emit_transport_ready:
            await self.receipt.progress(self.websocket)
        if not getattr(self, "_recording_only", False):
            self._queue_loading_pcm(message, pcm_payload)

    async def _finish_readiness_check(
        self, readiness_task: asyncio.Task[Any], ready_started_at: float,
    ) -> bool:
        try:
            ready = bool(readiness_task.result())
        except Exception as exc:
            ready = False
            _log.warning(
                "asr.stream.ready_check_failed",
                session_id=self.session_id,
                provider=self.provider_metadata["provider"],
                error=str(exc),
            )
        if not ready:
            if self.record_on_load_failure:
                return await self._record_pending(readiness_task, "asr_ready_timeout")
            return await self._finish_before_readiness(
                readiness_task,
                error_code="asr_ready_timeout",
                message="本地实时识别模型未在限定时间内就绪，会议录音已保存，请稍后重新转写。",
                reason="asr_ready_timeout",
            )
        readiness_latency_ms = round((time.monotonic() - ready_started_at) * 1000, 1)
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "asr_ready",
                    "supports_end_samples": self.audio_writer is not None,
                    "provider": self.provider_metadata["provider"],
                    "ready": True,
                    "ready_latency_ms": readiness_latency_ms,
                    **self.correction_mode_metadata(),
                    "message": (
                        "实时识别已就绪；本地精修因资源限制暂不可用，闭合识别原文将保存。"
                        if self.refiner_readiness_resource_reason else "实时识别已就绪。"
                    ),
                    **({"offline_refinement_ready": not bool(self.refiner_readiness_resource_reason),
                        "offline_refinement_reason": self.refiner_readiness_resource_reason}
                       if self.refiner_readiness_waiter is not None else {}),
                    **({"offline_refinement_ready": False,
                        "offline_refinement_reason": "meeting_llm_only"} if self.llm_only_correction else {}),
                },
                ensure_ascii=False,
            )
        )
        self._mark_real_asr_ready_healthy()
        return True

    async def _next_stream_message(self) -> dict[str, Any]:
        if self.pending_messages:
            return self._take_buffered_message()
        if getattr(self, "recording_pump", None) is not None:
            return await self.recording_pump.next_message()
        return self._decode_stream_message(await self._read_after_prepare())

    async def _read_after_prepare(self):
        task = getattr(self, "_handoff_read", None)
        if task is None:
            return await self.websocket.receive()
        self._handoff_read = None
        return await task
