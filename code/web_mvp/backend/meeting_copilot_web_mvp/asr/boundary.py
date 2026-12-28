"""Coordinate VAD endpoints and causal acknowledgements from the resident worker."""
from __future__ import annotations

from dataclasses import dataclass
import json
import time
from typing import Any, Callable

from meeting_copilot_web_mvp.funasr_resident import (
    FunasrResidentBoundaryTimeoutError,
    FunasrResidentUnavailableError,
)

from .capture import _native_pcm_event_identity
from .constants import (
    FUNASR_BOUNDARY_ACK_TIMEOUT_S,
    FUNASR_BOUNDARY_MAX_WAIT_ATTEMPTS,
    FUNASR_BOUNDARY_MAX_WAIT_S,
    FUNASR_BOUNDARY_MIN_WAIT_S,
    FUNASR_BOUNDARY_RECOVERY_WAIT_S,
    VAD_ENDPOINT_SILENCE_MS,
    VAD_MAX_SEGMENT_GRACE_MS,
    VAD_MAX_SEGMENT_MS,
    _log,
)
from .protocols import _FunasrBoundaryRecoveryFailed


@dataclass(frozen=True)
class _BoundaryWait:
    boundary_id: str
    started_at: float
    remaining_s: float
    recovering: bool
    timeout_s: float
    attempt: int


class BoundaryMixin:
    def _funasr_boundary_is_imminent(self) -> bool:
        if not self.segment_has_speech:
            return False
        segment_start_ms = int(
            self.segment_speech_start_ms
            if self.segment_speech_start_ms is not None
            else self.endpoint_committed_end_ms
        )
        candidate_duration_ms = max(0, self._current_stream_end_ms() - segment_start_ms)
        return bool(
            self.endpoint_silence_ms >= VAD_ENDPOINT_SILENCE_MS
            or (
                candidate_duration_ms >= VAD_MAX_SEGMENT_MS
                and self.endpoint_silence_ms > 0
            )
            or candidate_duration_ms
            >= VAD_MAX_SEGMENT_MS + VAD_MAX_SEGMENT_GRACE_MS
        )

    async def _synchronize_funasr_boundary(self, *, force_boundary: bool) -> dict[str, Any]:
        if not self.is_funasr_realtime or not self.segment_has_speech:
            return {
                "acknowledged": True,
                "status": "not_required",
                "boundary_id": None,
            }
        if not force_boundary and not self._funasr_boundary_is_imminent():
            return {
                "acknowledged": True,
                "status": "not_due",
                "boundary_id": None,
            }
        flush_utterance = getattr(self.recognizer, "flush_utterance", None)
        if not callable(flush_utterance):
            # The legacy one-shot sidecar predates the resident JSONL protocol.
            # Preserve that adapter's existing endpoint behavior; production
            # resident sessions use the causal ACK path below.
            return {
                "acknowledged": True,
                "status": "unsupported",
                "boundary_id": None,
            }
        flush_utterance, wait = await self._prepare_boundary_wait(flush_utterance, force_boundary)
        try:
            boundary_events = await self._run_blocking(
                flush_utterance, wait.boundary_id, timeout=wait.timeout_s,
            )
        except (FunasrResidentBoundaryTimeoutError, TimeoutError):
            return await self._handle_boundary_timeout(wait, force_boundary)
        except FunasrResidentUnavailableError as exc:
            reason = "funasr_boundary_failed"
            self.provider_metadata["degradation_reasons"].append(reason)
            _log.warning(
                "asr.stream.funasr_boundary_failed",
                session_id=self.session_id,
                boundary_id=wait.boundary_id,
                error_class=type(exc).__name__,
            )
            raise _FunasrBoundaryRecoveryFailed(reason) from exc
        return await self._acknowledge_boundary(wait, boundary_events)

    async def _prepare_boundary_wait(
        self, flush_utterance: Callable[..., Any], force_boundary: bool,
    ) -> tuple[Callable[..., Any], _BoundaryWait]:
        if self.pending_funasr_boundary_id is None:
            self.funasr_boundary_sequence += 1
            self.pending_funasr_boundary_id = (
                f"utterance-boundary-{self.funasr_boundary_sequence:08d}"
            )
            self.pending_funasr_boundary_started_at = time.monotonic()
            self.pending_funasr_boundary_attempts = 0
            self.pending_funasr_boundary_budget_exhausted = False
            self.pending_funasr_boundary_force = force_boundary
        boundary_id = self.pending_funasr_boundary_id
        started_at = time.monotonic()
        boundary_started_at = self.pending_funasr_boundary_started_at or started_at
        elapsed_s = max(0.0, started_at - boundary_started_at)
        remaining_s = max(0.0, FUNASR_BOUNDARY_MAX_WAIT_S - elapsed_s)
        recovering = self.pending_funasr_boundary_budget_exhausted or (
            self.pending_funasr_boundary_attempts >= FUNASR_BOUNDARY_MAX_WAIT_ATTEMPTS
        ) or remaining_s <= 0
        if recovering:
            self.pending_funasr_boundary_budget_exhausted = True
            # The worker may have completed after both caller wait slices.
            # Only the resident adapter can safely wait on that existing token
            # without enqueueing another flush/reset. Never keep receiving
            # audio with an exhausted barrier and an ever-growing PCM buffer.
            flush_utterance = getattr(self.recognizer, "wait_for_utterance_boundary", None)
            await self.websocket.send_text(json.dumps({"event_type": "asr_ready", "ready": False}))
            if not callable(flush_utterance):
                raise _FunasrBoundaryRecoveryFailed("funasr_boundary_ack_timeout")
            wait_timeout_s = FUNASR_BOUNDARY_RECOVERY_WAIT_S
        else:
            # A retry only receives the remaining absolute normal budget.
            wait_timeout_s = min(FUNASR_BOUNDARY_ACK_TIMEOUT_S, remaining_s)
            wait_timeout_s = max(FUNASR_BOUNDARY_MIN_WAIT_S, wait_timeout_s)
            self.pending_funasr_boundary_attempts += 1
        return flush_utterance, _BoundaryWait(
            boundary_id, started_at, remaining_s, recovering, wait_timeout_s,
            self.pending_funasr_boundary_attempts,
        )

    async def _handle_boundary_timeout(
        self, wait: _BoundaryWait, force_boundary: bool,
    ) -> dict[str, Any]:
        reason = "funasr_boundary_ack_timeout"
        self.provider_metadata["degradation_reasons"].append(reason)
        _log.warning(
            "asr.stream.funasr_boundary_timeout",
            session_id=self.session_id,
            boundary_id=wait.boundary_id,
            elapsed_ms=round((time.monotonic() - wait.started_at) * 1_000, 1),
            recovering=wait.recovering,
            boundary_diagnostics=[
                item for item in self._boundary_diagnostics()
                if item.get("boundary_id") == wait.boundary_id
            ],
        )
        if wait.recovering:
            raise _FunasrBoundaryRecoveryFailed(reason) from None
        if self.pending_funasr_boundary_attempts >= FUNASR_BOUNDARY_MAX_WAIT_ATTEMPTS:
            self.pending_funasr_boundary_budget_exhausted = True
            # Depth is bounded to one recovery call. This call consumes no
            # further input and cannot enqueue another worker command.
            return await self._synchronize_funasr_boundary(force_boundary=force_boundary)
        return {
            "acknowledged": False,
            "status": "timeout",
            "boundary_id": wait.boundary_id,
            "boundary_diagnostics": self._boundary_diagnostics(),
            "error_code": reason,
            "wait_timeout_ms": round(wait.timeout_s * 1_000, 1),
            "wait_budget_remaining_ms": round(wait.remaining_s * 1_000, 1),
            "wait_attempt": wait.attempt,
            "wait_budget_exhausted": self.pending_funasr_boundary_attempts
            >= FUNASR_BOUNDARY_MAX_WAIT_ATTEMPTS,
        }

    async def _acknowledge_boundary(
        self, wait: _BoundaryWait, boundary_events: list[dict[str, Any]],
    ) -> dict[str, Any]:
        # Reader dispatch is FIFO: these residual partials were emitted before
        # the matching ACK. Merge them while the original raw PCM is still
        # owned by this endpoint, then run the authoritative refinement.
        await self._process_recognizer_events(
            [dict(event) for event in boundary_events],
            native_frame=self.last_native_frame,
        )
        self.pending_funasr_boundary_id = None
        self.pending_funasr_boundary_started_at = None
        self.pending_funasr_boundary_attempts = 0
        self.pending_funasr_boundary_budget_exhausted = False
        self.pending_funasr_boundary_force = False
        if wait.recovering:
            _log.info(
                "asr.stream.funasr_boundary_recovered",
                session_id=self.session_id,
                boundary_id=wait.boundary_id,
                elapsed_ms=round((time.monotonic() - wait.started_at) * 1_000, 1),
            )
            await self.websocket.send_text(json.dumps({"event_type": "asr_ready", "ready": True}))
        return {
            "acknowledged": True,
            "status": "recovered" if wait.recovering else "acknowledged",
            "boundary_id": wait.boundary_id,
            "boundary_diagnostics": self._boundary_diagnostics(),
            "event_count": len(boundary_events),
            "wait_timeout_ms": round(wait.timeout_s * 1_000, 1),
            "wait_budget_remaining_ms": round(wait.remaining_s * 1_000, 1),
            "wait_attempt": wait.attempt,
        }

    async def _process_endpoint_boundary(
        self, *, force_boundary: bool = False,
    ) -> tuple[bool, bool, dict[str, Any]]:
        if not force_boundary and not self._funasr_boundary_is_imminent():
            return False, False, {
                "acknowledged": True,
                "status": "not_due",
                "boundary_id": None,
            }
        boundary_result = await self._synchronize_funasr_boundary(
            force_boundary=force_boundary,
        )
        if not boundary_result["acknowledged"]:
            # Fail closed: retain endpoint_candidate and segment_pcm_buffer so
            # the same token can be retried by FLUSH or END.
            return False, False, boundary_result
        endpoint_event = await self._maybe_vad_endpoint_event(
            force_boundary=force_boundary,
            online_terminal_boundary=bool(
                self.is_funasr_realtime
                and boundary_result.get("acknowledged")
                and boundary_result.get("status") in {"acknowledged", "recovered"}
                and boundary_result.get("boundary_id")
            ),
        )
        if endpoint_event is None:
            # The resident ACK is a causal hand-off: the worker has already
            # discarded or consumed this utterance and reset its streaming
            # cache.  Even when refinement produces no usable text, the host
            # must close the matching VAD segment as well.  Keeping
            # ``segment_has_speech`` set here makes every following silence
            # frame look like another due endpoint, creating a flush storm and
            # eventually exhausting the 1.25s ACK budget behind preview work.
            self._clear_endpoint_candidate()
            self._reset_segment_audio()
            await self._run_blocking(
                self._upsert_live_session,
                self._current_session_streaming_events(),
                self._current_degradation_reasons(),
            )
            return True, False, boundary_result
        final_committed = await self._publish_endpoint_event(endpoint_event)
        return True, final_committed, boundary_result

    async def _publish_endpoint_event(self, endpoint_event: dict[str, Any]) -> bool:
        endpoint_event = self._normalize_capture_event(endpoint_event)
        endpoint_event.update(_native_pcm_event_identity(self.last_native_frame))
        endpoint_outgoing_events = [endpoint_event]
        final_committed = False
        if endpoint_event.get("event_type") == "final":
            final_committed = self._append_accumulated_final(
                endpoint_event,
                getattr(self.recognizer, "_seq", len(self.accumulated_finals) + 1),
            )
            if final_committed:
                live_events = await self._run_blocking(
                    self._upsert_and_commit_final,
                    self._current_session_streaming_events(),
                    self._current_degradation_reasons(),
                    endpoint_event,
                )
                endpoint_outgoing_events.extend(
                    self._unsent_realtime_candidate_events(live_events)
                )
            else:
                await self._run_blocking(
                    self._upsert_live_session,
                    self._current_session_streaming_events(),
                    self._current_degradation_reasons(),
                )
        elif (
            endpoint_event.get("event_type") == "partial"
            and self._remember_live_partial(endpoint_event)
        ):
            await self._run_blocking(
                self._upsert_live_session,
                self._current_session_streaming_events(),
                self._current_degradation_reasons(),
            )
        endpoint_finalized = endpoint_event.get("event_type") == "final"
        if endpoint_finalized:
            # Persistence owns this PCM before transport does. If the peer
            # disconnects while the final is being sent, the abort path must
            # not refine and commit the same audio as a disconnect backfill.
            self._clear_endpoint_candidate()
            self._reset_segment_audio()
        for outgoing_event in endpoint_outgoing_events:
            await self.websocket.send_text(json.dumps(outgoing_event, ensure_ascii=False))
        if not endpoint_finalized:
            self._clear_endpoint_candidate()
            self._reset_segment_audio()
        return final_committed
