"""Checkpoint, backfill and close an interrupted WebSocket in the original order."""

from __future__ import annotations

import json
import time

from .capture import _content_free_asr_diagnostics
from .constants import _log
from .helpers import _exception_origin
from .protocols import _FunasrBoundaryRecoveryFailed


class InterruptionMixin:
    async def _interrupt(self, exc: BaseException) -> None:
        boundary_recovery_failed = isinstance(exc, _FunasrBoundaryRecoveryFailed)
        if boundary_recovery_failed:
            self.provider_metadata["degradation_reasons"].append(
                "asr_stream_terminated_after_boundary_timeout"
                if exc.error_code == "funasr_boundary_ack_timeout"
                else "asr_stream_terminated_after_boundary_failure"
            )
        await self._checkpoint_interrupted_audio()
        abort = getattr(self.recognizer, "abort", None)
        if callable(abort):
            try:
                await self._run_blocking(abort)
            except Exception as abort_exc:
                _log.warning("asr.stream.abort_failed", session_id=self.session_id, error=str(abort_exc))
        await self._persist_interruption()
        _log.warning(
            "asr.stream.aborted",
            session_id=self.session_id,
            error_class=type(exc).__name__,
            error_origin=_exception_origin(exc),
            asr_diagnostics=_content_free_asr_diagnostics(getattr(self.recognizer, "shutdown_diagnostics", {})),
        )
        await self._close_interrupted_stream(exc, boundary_recovery_failed)

    async def _checkpoint_interrupted_audio(self) -> None:
        await self._abort_diarization()
        if self.audio_writer is not None:
            try:
                await self._run_blocking(self._close_audio_writer, interrupted=True)
            except Exception as audio_exc:
                _log.warning(
                    "asr.stream.audio_checkpoint_failed",
                    session_id=self.session_id,
                    error=str(audio_exc),
                )
        if not self.finalization_started:
            try:
                await self._run_blocking(self._backfill_interrupted_tail)
            except Exception as backfill_exc:
                self.provider_metadata["degradation_reasons"].append("offline_refinement_unavailable")
                self.interrupted_backfill_state = {
                    **self.interrupted_backfill_state,
                    "schema_version": "transcript_backfill.v1",
                    "status": "failed",
                    "error_class": type(backfill_exc).__name__,
                    "updated_at_ms": time.time_ns() // 1_000_000,
                }
                _log.warning(
                    "asr.stream.interrupted_tail_backfill_failed",
                    session_id=self.session_id,
                    error_class=type(backfill_exc).__name__,
                )

    async def _persist_interruption(self) -> None:
        if self.asr_live_repo is not None:
            try:
                if self.finalization_started:
                    end_of_stream = {
                        "event_type": "end_of_stream",
                        "end_ms": self._current_stream_end_ms(),
                        "received_at_ms": self._current_stream_end_ms(),
                    }
                    await self._run_blocking(
                        self._upsert_live_session,
                        [*self._current_session_streaming_events(), end_of_stream],
                        self._current_degradation_reasons(),
                    )
                else:
                    await self._run_blocking(
                        self._upsert_live_session,
                        self._current_session_streaming_events(),
                        [*self._current_degradation_reasons(), "stream_interrupted"],
                    )
            except Exception as persist_exc:
                _log.warning(
                    "asr.stream.interrupted_persist_failed",
                    session_id=self.session_id,
                    error=str(persist_exc),
                )

    async def _close_interrupted_stream(self, exc: BaseException, boundary_recovery_failed: bool) -> None:
        try:
            if boundary_recovery_failed:
                # Cleanup and recording persistence precede the terminal
                # transport error. Existing clients reconnect on socket close.
                await self._shutdown_session_executor()
                await self.websocket.send_text(
                    json.dumps(
                        {
                            "event_type": "provider_error",
                            "error_code": exc.error_code,
                            "message": (
                                "实时转写的句段确认未完成，正在尝试重连；已收到的录音已保留。"
                                if self.audio_asset and self.audio_asset.get("saved")
                                else "实时转写的句段确认未完成，正在尝试重连。"
                            ),
                            "provider": self.provider_metadata["provider"],
                            "provider_mode": self.provider_metadata["provider_mode"],
                            "degradation_reasons": self._current_degradation_reasons(),
                            "boundary_id": self.pending_funasr_boundary_id,
                            "boundary_diagnostics": self._boundary_diagnostics(),
                            "recording_saved": bool(self.audio_asset and self.audio_asset.get("saved")),
                            "recoverable": True,
                        },
                        ensure_ascii=False,
                    )
                )
        except Exception:
            pass
        try:
            await self.websocket.close()
        except Exception:
            pass
