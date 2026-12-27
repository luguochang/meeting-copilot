"""Receive PCM frames and explicit FLUSH or END commands in wire order."""

from __future__ import annotations

import json
from typing import Any

from meeting_copilot_web_mvp.audio_assets import Float32PcmPayloadError
from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmProtocolError

from .recording_pump import RecordingPump
from .capture import _float32_pcm_duration_ms, _float32_pcm_rms, _native_pcm_event_identity
from .constants import VAD_PREROLL_MS, VAD_SILENCE_RMS_THRESHOLD


class StreamInputMixin:
    async def _record_and_stream(self):
        if self.audio_writer is None or self.provider_metadata["is_mock"]:
            return await self._receive_frames()
        self.recording_pump = RecordingPump(self)
        await self.recording_pump.run()

    async def _receive_frames(self) -> None:
        while True:
            if self.pending_funasr_boundary_id is not None:
                # Finish the already enqueued barrier before reading more PCM.
                # The worker may have reset its cache after a late ACK; audio
                # from the next utterance must not enter the retained old span.
                await self._process_endpoint_boundary(force_boundary=self.pending_funasr_boundary_force)
            try:
                msg = await self._next_stream_message()
            except (NativePcmProtocolError, Float32PcmPayloadError) as exc:
                await self._finish_invalid_audio_payload(exc)
                return
            if await self._dispatch_frame(msg):
                return

    async def _accept_pcm(self, msg: dict[str, Any]) -> bool:
        pcm_payload = msg["bytes"]
        try:
            self.chunk_ms = _float32_pcm_duration_ms(pcm_payload)
            pcm_rms = _float32_pcm_rms(pcm_payload)
            audio_activity = self._observe_audio_activity(pcm_payload)
        except Float32PcmPayloadError as exc:
            await self._finish_invalid_audio_payload(exc)
            return False
        self._buffer_segment_audio(pcm_payload, pcm_rms)
        if audio_activity is not None:
            audio_activity.update(_native_pcm_event_identity(msg.get("_native_pcm_frame")))
        if audio_activity is not None and self.on_audio_active is not None:
            await self._run_blocking(self.on_audio_active, audio_activity)
        events = await self._run_blocking(
            self._record_and_recognize_audio_payload,
            pcm_payload,
            audio_already_recorded=bool(msg.get("_audio_recorded")),
            native_frame=msg.get("_native_pcm_frame"),
        )
        if pcm_rms <= VAD_SILENCE_RMS_THRESHOLD:
            self.endpoint_silence_ms += self.chunk_ms
        else:
            self.endpoint_silence_ms = 0
        await self._process_recognizer_events(
            events,
            native_frame=msg.get("_native_pcm_frame"),
        )
        await self._process_endpoint_boundary()
        return True

    def _buffer_segment_audio(self, pcm_payload: bytes, pcm_rms: float) -> None:
        segment_start_before_chunk_ms = self._current_stream_end_ms()
        if pcm_rms > VAD_SILENCE_RMS_THRESHOLD and not self.segment_has_speech:
            self.segment_speech_start_ms = segment_start_before_chunk_ms
            preroll_bytes = int(VAD_PREROLL_MS * 16_000 * 4 / 1_000)
            self.segment_speech_start_offset_bytes = max(
                0,
                len(self.segment_pcm_buffer) - preroll_bytes,
            )
            self.segment_has_speech = True
        if pcm_rms > VAD_SILENCE_RMS_THRESHOLD:
            self.segment_voiced_ms += self.chunk_ms
        self.stream_elapsed_ms += self.chunk_ms
        self.segment_pcm_buffer.extend(pcm_payload)
        if not self.segment_has_speech:
            # Audio is still persisted by the recording writer; this
            # bounded buffer is only for the next ASR refinement.
            max_preroll_bytes = int(VAD_PREROLL_MS * 16_000 * 4 / 1_000)
            if len(self.segment_pcm_buffer) > max_preroll_bytes:
                del self.segment_pcm_buffer[:-max_preroll_bytes]

    async def _flush_utterance(self) -> None:
        (
            boundary_processed,
            final_committed,
            boundary_result,
        ) = await self._process_endpoint_boundary(
            force_boundary=True,
        )
        await self.websocket.send_text(
            json.dumps(
                {
                    "event_type": "flush_complete",
                    "boundary_processed": boundary_processed,
                    "final_committed": final_committed,
                    "boundary_acknowledged": bool(boundary_result["acknowledged"]),
                    "boundary_status": boundary_result["status"],
                    "boundary_diagnostics": boundary_result.get("boundary_diagnostics", []),
                    **({"boundary_id": boundary_result["boundary_id"]} if boundary_result.get("boundary_id") else {}),
                    **({"error_code": boundary_result["error_code"]} if boundary_result.get("error_code") else {}),
                },
                ensure_ascii=False,
            )
        )
