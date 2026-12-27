"""END handling: close the writer, drain recognition, persist and notify the client."""

from __future__ import annotations

import json
from typing import Any

from .capture import _content_free_asr_diagnostics, _native_pcm_event_identity
from .constants import _log
from .capture_receipt import end_receipt


class FinalizationMixin:
    async def _finish_stream(self) -> bool:
        """Return False only when a zero-length retained span resumes the receive loop."""
        terminal_boundary_failed = await self._seal_after_boundary()
        final_events = await self._stop_recognizer(terminal_boundary_failed)
        self.finalization_started = True
        asr_shutdown_diagnostics = _content_free_asr_diagnostics(getattr(self.recognizer, "shutdown_diagnostics", {}))
        pending_refinement_audio = self._pending_terminal_audio(terminal_boundary_failed, final_events)
        normalized_final_events, newly_appended_finals = await self._collect_worker_events(
            final_events, pending_refinement_audio, terminal_boundary_failed
        )
        if self.is_funasr_realtime and not self.endpoint_candidate:
            self._restore_endpoint_candidate()
            # The candidate may only become available after the first
            # pending-audio check above (for example, when a reconnect
            # restores a persisted FunASR terminal snapshot). Re-run
            # the protocol-tail admission now so END can refine and
            # commit that bounded PCM exactly once. A prior
            # authoritative final still suppresses a text-only stale
            # tail; voiced PCM remains admitted through the original
            # ``segment_has_speech`` path.
            if (
                not terminal_boundary_failed
                and not pending_refinement_audio
                and not self.accumulated_finals
                and self.segment_pcm_buffer
            ):
                pending_refinement_audio = self._has_meaningful_endpoint_tail(
                    require_persisted_partial=True,
                )
        if (
            self.is_funasr_realtime
            and pending_refinement_audio
            and not normalized_final_events
            and self.endpoint_candidate.get("text")
        ):
            if not await self._finalize_retained_candidate(
                normalized_final_events, newly_appended_finals, terminal_boundary_failed
            ):
                return False
        if (
            self.is_funasr_realtime
            and not terminal_boundary_failed
            and not pending_refinement_audio
            and self.accumulated_finals
        ):
            # Any remaining online partial is a terminal snapshot for
            # audio already committed by the authoritative endpoint.
            # Keeping it would surface a duplicate active tail.
            self.latest_partials.clear()
        self._clear_resolved_refinement_degradation()
        await self._publish_terminal_events(normalized_final_events, newly_appended_finals)
        await self._send_end_of_stream(asr_shutdown_diagnostics)
        return True

    async def _seal_after_boundary(self) -> bool:
        terminal_boundary_failed = False
        if self.pending_funasr_boundary_id is not None:
            # Retry the same token before ending the resident session.
            # A late ACK can now close the retained PCM exactly once.
            # If it still does not arrive, END must not bypass the
            # causal barrier by promoting an offline refinement.
            _, _, terminal_boundary_result = await self._process_endpoint_boundary(force_boundary=True)
            terminal_boundary_failed = not bool(terminal_boundary_result["acknowledged"])
        await self._run_blocking(self._close_audio_writer)
        return terminal_boundary_failed

    async def _stop_recognizer(self, terminal_boundary_failed: bool):
        if terminal_boundary_failed:
            # The causal boundary never became safe to finalize. A
            # resident worker may still be draining a large FIFO and
            # ``finalize`` can wait for its full session budget (up to
            # 30s), which is longer than the browser END deadline.
            # Abort the ASR session instead: keep the recorded PCM and
            # timeout diagnostics, but close this stream promptly and
            # never promote an unacknowledged snapshot to final text.
            self.provider_metadata["degradation_reasons"].append("asr_stream_terminated_after_boundary_timeout")
            abort = getattr(self.recognizer, "abort", None)
            if callable(abort):
                try:
                    await self._run_blocking(abort)
                except Exception as abort_exc:
                    _log.warning(
                        "asr.stream.boundary_timeout_abort_failed",
                        session_id=self.session_id,
                        error_class=type(abort_exc).__name__,
                    )
            final_events = []
            # Treat the bounded abort as the terminal lifecycle action
            # so the exception path does not attempt an unsafe offline
            # backfill over the unresolved boundary.
            return final_events
        return await self._run_blocking(self.recognizer.finalize)

    def _pending_terminal_audio(self, terminal_boundary_failed: bool, final_events) -> bool:
        # A bounded pre-roll buffer may contain room tone even when no
        # voiced frame was observed. Never refine that noise into a
        # terminal final merely because the meeting has no prior text.
        pending_refinement_audio = bool(
            not terminal_boundary_failed and self.segment_has_speech and self.segment_pcm_buffer
        )
        if (
            not terminal_boundary_failed
            and not pending_refinement_audio
            and not self.accumulated_finals
            and self.segment_pcm_buffer
        ):
            # A FunASR reconnect can leave a meaningful terminal
            # snapshot without a voiced RMS frame in this socket's
            # short pre-roll. Preserve that protocol evidence, while
            # still rejecting a pure-silence/no-text tail.
            pending_refinement_audio = self._has_meaningful_endpoint_tail(
                require_persisted_partial=True,
            )
            if not pending_refinement_audio:
                pending_refinement_audio = any(
                    str(event.get("event_type") or "") == "final"
                    and self._has_meaningful_endpoint_tail(
                        event,
                        require_persisted_partial=True,
                    )
                    for event in final_events
                )
        return pending_refinement_audio

    async def _publish_terminal_events(self, normalized_final_events, newly_appended_finals) -> None:
        finalize_candidate_events: list[dict[str, Any]] = []
        if self.asr_live_repo is not None and self.accumulated_finals:
            try:
                live_events = await self._run_blocking(
                    self._upsert_and_commit_finals,
                    self._current_session_streaming_events(),
                    list(self.provider_metadata["degradation_reasons"]),
                    newly_appended_finals,
                )
                finalize_candidate_events = self._unsent_realtime_candidate_events(live_events)
            except Exception as exc:
                _log.warning(
                    "asr.stream.persist_before_finalize_send_failed", session_id=self.session_id, error=str(exc)
                )
        for outgoing_event in [*normalized_final_events, *finalize_candidate_events]:
            await self.websocket.send_text(json.dumps(outgoing_event, ensure_ascii=False))

    async def _send_end_of_stream(self, asr_shutdown_diagnostics: dict[str, Any]) -> None:
        degradation_reasons = self._current_degradation_reasons()
        if not self.accumulated_finals:
            if self.saw_empty_final:
                degradation_reasons.append("asr_final_empty")
            else:
                degradation_reasons.append("asr_no_final")
        end_of_stream = {
            "event_type": "end_of_stream",
            **end_receipt(self.audio_asset),
            "end_ms": self._current_stream_end_ms(),
            "received_at_ms": self._current_stream_end_ms(),
            **_native_pcm_event_identity(self.last_native_frame),
            **({"asr_shutdown_diagnostics": asr_shutdown_diagnostics} if asr_shutdown_diagnostics else {}),
        }
        if self.asr_live_repo is not None:
            streaming_events = [*self._current_session_streaming_events(), end_of_stream]
            try:
                live_events = await self._run_blocking(
                    self._upsert_live_session,
                    streaming_events,
                    degradation_reasons,
                )
                for outgoing_event in self._unsent_realtime_candidate_events(live_events):
                    await self.websocket.send_text(json.dumps(outgoing_event, ensure_ascii=False))
            except Exception as exc:
                _log.warning("asr.stream.persist_failed", session_id=self.session_id, error=str(exc))
        await self._finish_diarization()
        await self._shutdown_session_executor()
        # The browser stop path waits for this explicit terminal frame
        # before releasing its socket. Persist and finalize first so a
        # received end_of_stream also proves the resident session has
        # returned to the pool; a quiet period after an early final is
        # not a terminal condition.
        await self.websocket.send_text(json.dumps(end_of_stream, ensure_ascii=False))
        await self.websocket.close()
        _log.info(
            "asr.stream.end",
            session_id=self.session_id,
            chunks=self.recognizer._seq,
            finals=len(self.accumulated_finals),
        )
