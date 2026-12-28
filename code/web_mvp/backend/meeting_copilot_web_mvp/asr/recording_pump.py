"""Persist frames on a single ordered reader, independent of recognition barriers."""
from __future__ import annotations

import asyncio
import json

from ..audio_assets import Float32PcmPayloadError
from .audio_recorder import RecordingSealError
from .capture import _decode_native_pcm_payload
from .capture_receipt import end_receipt
from .constants import STREAM_FLUSH_COMMAND, _log
from .protocols import _FunasrBoundaryRecoveryFailed

MAX_LAG_BYTES = 60 * 16_000 * 4
MAX_LAG_MESSAGES = 3000


class RecordingPump:
    def __init__(self, session):
        self.session = session
        self.queue = asyncio.Queue()
        self.lag_bytes = 0
        self.record_only = False
        self.input_error = None
        self.failed_write = False
        self.pending_write = None

    async def run(self):
        session = self.session
        # END can already be queued by the readiness buffer.
        reader = None if session.receipt.ended else asyncio.create_task(self._record_frames())
        try:
            await session._receive_frames()
        except RecordingSealError:
            raise
        except Exception as exc:
            if self.input_error is exc or session.finalization_started or self.failed_write:
                raise
            await self._recover_recognizer(exc, reader)
        finally:
            if reader is not None:
                if not reader.done():
                    reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if self.pending_write is not None:
                await self.pending_write

    async def _record_frames(self):
        try:
            while True:
                message = await self.session._read_after_prepare()
                if message.get("type") == "websocket.disconnect":
                    raise ConnectionError("recording transport disconnected")
                if message.get("bytes") is not None:
                    message = await self._persist_frame(message)
                else:
                    message = self.session.receipt.decode_end(message)
                if not self.record_only:
                    self._offer(message)
                elif message.get("text") == STREAM_FLUSH_COMMAND:
                    await self._notify({"event_type": "flush_complete", "boundary_status": "recording_only",
                                        "boundary_processed": False, "final_committed": False})
                if message.get("text") == "END":
                    return
        except Exception as exc:
            self.input_error = exc
            self.queue.put_nowait(exc)

    async def _persist_frame(self, message):
        session = self.session
        pcm, native = _decode_native_pcm_payload(message["bytes"], decoder=session.native_decoder)
        self.pending_write = asyncio.create_task(asyncio.to_thread(
            session._record_audio_payload, pcm, native_frame=native,
        ))
        try:
            await asyncio.shield(self.pending_write)
        except Exception:
            self.failed_write = True
            self.pending_write = None
            raise
        self.pending_write = None
        if session.emit_transport_ready:
            await session.receipt.progress(session.websocket)
        return {"bytes": pcm, "_audio_recorded": True, "_native_pcm_frame": native}

    def _offer(self, message):
        self.lag_bytes += len(message.get("bytes") or b"")
        if self.queue.qsize() >= MAX_LAG_MESSAGES or self.lag_bytes > MAX_LAG_BYTES:
            # Backpressure may disable online text but never pauses the writer.
            self.record_only = True
            self.queue.put_nowait(BufferError("asr_preview_backlog"))
        else:
            self.queue.put_nowait(message)

    async def next_message(self):
        message = await self.queue.get()
        if isinstance(message, BaseException):
            raise message
        if message.get("bytes") is not None:
            self.lag_bytes -= len(message["bytes"])
            self.session.last_native_frame = message.get("_native_pcm_frame")
        return message

    async def _notify(self, payload):
        await self.session.websocket.send_text(json.dumps(payload, ensure_ascii=False))

    async def _recover_recognizer(self, exc, reader):
        session = self.session
        self.record_only = True
        reason = exc.error_code if isinstance(exc, _FunasrBoundaryRecoveryFailed) else "asr_recognizer_failed"
        if isinstance(exc, BufferError):
            reason = "asr_preview_backlog"
        _log.warning("asr.recording.continue_without_text", reason=reason, error_class=type(exc).__name__)
        session.provider_metadata["degradation_reasons"].append(reason)
        if not session.receipt.ended and self.input_error is None:
            await self._notify({
                "event_type": "asr_recording_only", "ready": False, "error_code": reason,
                "message": "录音中，转写待补", "recoverable": True,
            })
        await session._abort_before_readiness_terminal(None)
        await session._abort_diarization()
        if reader is not None:
            await reader
        if isinstance(self.input_error, Float32PcmPayloadError):
            return await session._finish_invalid_audio_payload(self.input_error)
        if self.input_error:
            raise self.input_error
        await session._run_blocking(session._close_audio_writer)
        if session.pending_funasr_boundary_id is not None:
            # Retain the no-ACK backfill guard without attempting offline decoding.
            session._backfill_interrupted_tail_once()
        session.finalization_started = True
        await session._persist_interruption()
        await session._shutdown_session_executor()
        await self._notify({
            "event_type": "end_of_stream", **end_receipt(session.audio_asset),
            "boundary_diagnostics": session._boundary_diagnostics(),
            "provider_mode": "recording_only", "error_code": reason, "recoverable": True,
            "message": "转写待补，请从录音恢复文字。",
        })
        await session.websocket.close()
