"""Keep the recording writer authoritative while the model is cold or unavailable."""
from __future__ import annotations

import asyncio
import json

from ..audio_assets import Float32PcmPayloadError
from ..native_pcm_protocol import NativePcmProtocolError
from .constants import STREAM_FLUSH_COMMAND, _log
from .capture_receipt import end_receipt

# 60 seconds of mono 16 kHz float32 (3.84 MB) including silence.
MAX_PENDING_SAMPLES = 60 * 16000


class LoadingCaptureMixin:
    def _queue_loading_pcm(self, message, pcm):
        start = self.loading_samples
        self.loading_samples += len(pcm) // 4
        if (self.pending_asr_audio_dropped or len(self.pending_messages) >= self.pending_message_limit
                or self.loading_samples > MAX_PENDING_SAMPLES):
            if not self.pending_asr_audio_dropped:
                self.provider_metadata["degradation_reasons"].append("asr_ready_buffer_overflow")
            self.pending_asr_audio_dropped = True
            return
        self.pending_messages.append({
            "bytes": pcm, "_audio_recorded": True, "_sample_start": start,
            "_native_pcm_decoded": True, "_native_pcm_frame": message.get("_native_pcm_frame"),
        })

    def _take_buffered_message(self):
        message = self.pending_messages.popleft()
        if "_sample_start" in message:
            if self.replayed_samples != message["_sample_start"]:
                raise RuntimeError("识别缓存采样位置不连续")
            self.replayed_samples += len(message["bytes"]) // 4
        return message

    async def _stop_during_load(self, message, readiness_task):
        if self.record_on_load_failure and not readiness_task.done():
            # A short recording may end before the CPU model is ready. Drain an
            # already admitted stream before falling back to offline recovery.
            await asyncio.wait({readiness_task}, timeout=4.0)
        if readiness_task.done() and not readiness_task.cancelled() and not readiness_task.exception():
            if readiness_task.result():
                self.pending_messages.append(message)
                return None
        reason = "asr_ready_timeout" if readiness_task.done() else "asr_not_ready_at_stop"
        if self.record_on_load_failure:
            return await self._record_pending(readiness_task, reason, ended=True)
        return await self._finish_before_readiness(
            readiness_task, error_code=reason,
            message="实时识别尚未就绪，本次会议录音已保存，可稍后重新转写。", reason=reason,
        )

    async def _record_pending(self, readiness_task, reason, *, ended=False):
        """Switch the existing writer to recording only, without replaying its persisted prefix."""
        self._recording_only = True
        self.pending_messages.clear()
        if reason not in self.provider_metadata["degradation_reasons"]:
            self.provider_metadata["degradation_reasons"].append(reason)
        self.provider_metadata["provider_mode"] = "recording_only"
        await self._abort_before_readiness_terminal(readiness_task)
        await self._abort_diarization()
        try:
            if not ended:
                await self.websocket.send_text(json.dumps({
                    "event_type": "asr_recording_only", "ready": False, "error_code": reason,
                    "message": "录音中，转写待补", "recoverable": True,
                }, ensure_ascii=False))
                ended = await self._record_until_end()
        except (NativePcmProtocolError, Float32PcmPayloadError) as exc:
            return await self._finish_invalid_audio_payload(exc)
        except Exception as exc:
            _log.warning("asr.pending_capture.interrupted", error_class=type(exc).__name__)
        finally:
            if self.audio_writer is not None:
                await self._persist_terminal_readiness_stream(self._current_degradation_reasons())
        if ended:
            await self._shutdown_session_executor()
            await self.websocket.send_text(json.dumps({
                "event_type": "end_of_stream", **end_receipt(self.audio_asset),
                "provider_mode": "recording_only", "error_code": reason, "recoverable": True,
                "message": "转写待补，请在会后从录音恢复文字。",
            }, ensure_ascii=False))
            await self.websocket.close()
        return False

    async def _record_until_end(self):
        while True:
            message = self._decode_stream_message(await self._read_after_prepare())
            if message.get("type") == "websocket.disconnect":
                return False
            if message.get("text") == "END":
                return True
            if message.get("text") == STREAM_FLUSH_COMMAND:
                await self.websocket.send_text(json.dumps({
                    "event_type": "flush_complete", "boundary_processed": False,
                    "final_committed": False, "boundary_status": "recording_only",
                }))
            if message.get("bytes") is not None:
                pcm = message["bytes"]
                await self._buffer_readiness_pcm(message, pcm, self._observe_audio_activity(pcm))
