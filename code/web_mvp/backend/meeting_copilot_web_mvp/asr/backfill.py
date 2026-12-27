"""Persist and recover an interrupted utterance from its retained audio."""
from __future__ import annotations

import time
from typing import Any

from meeting_copilot_web_mvp.asr_refiner import RefinementResult

from .capture import _native_pcm_event_identity
from .constants import VAD_INTERRUPTED_BACKFILL_MIN_VOICED_MS, _log
from .helpers import (
    _asr_confidence_metadata,
    _is_meaningful_authoritative_final,
    _refinement_degradation_reason,
)


class BackfillMixin:
    def _backfill_interrupted_tail_once(self) -> bool:
        if self.is_funasr_realtime and self.pending_funasr_boundary_id is not None:
            # A transport or finalizer failure must not turn the disconnect
            # recovery path into a way around the resident worker's causal ACK.
            # The sealed recording remains available for a later audited retry.
            reason = "funasr_boundary_unacknowledged"
            self.provider_metadata["degradation_reasons"].append(reason)
            self.interrupted_backfill_state = {
                **self.interrupted_backfill_state,
                "schema_version": "transcript_backfill.v1",
                "status": "blocked",
                "error_class": reason,
                "boundary_id": self.pending_funasr_boundary_id,
                "updated_at_ms": time.time_ns() // 1_000_000,
            }
            return False
        protocol_tail = self._has_meaningful_endpoint_tail(
            require_persisted_partial=True,
        )
        if not self.is_funasr_realtime or not self.segment_pcm_buffer:
            return False
        if self.segment_has_speech:
            if self.segment_voiced_ms < VAD_INTERRUPTED_BACKFILL_MIN_VOICED_MS:
                return False
        elif not protocol_tail:
            return False
        segment_start_ms = int(
            self.segment_speech_start_ms
            if self.segment_speech_start_ms is not None
            else self.endpoint_candidate.get("start_ms") or self.endpoint_committed_end_ms
        )
        segment_end_ms = max(
            segment_start_ms,
            self._current_stream_end_ms() - self.endpoint_silence_ms,
        )
        self.interrupted_backfill_state = {
            "schema_version": "transcript_backfill.v1",
            "status": "running",
            "capture_epoch": max(0, int(self.native_capture_epoch or 0)),
            "start_ms": segment_start_ms,
            "end_ms": segment_end_ms,
            "attempt": int(self.interrupted_backfill_state.get("attempt") or 0) + 1,
            "updated_at_ms": time.time_ns() // 1_000_000,
        }
        self._upsert_live_session(
            self._current_session_streaming_events(),
            [*self._current_degradation_reasons(), "stream_interrupted"],
        )
        return self._refine_interrupted_tail(segment_start_ms, segment_end_ms)

    def _refine_interrupted_tail(self, segment_start_ms: int, segment_end_ms: int) -> bool:
        speech_offset = max(0, int(self.segment_speech_start_offset_bytes or 0))
        refinement = self.refine_selected_pcm(bytes(self.segment_pcm_buffer[speech_offset:]))
        refined_text = refinement.text.strip()
        rejected_short_text = bool(
            refinement.authoritative
            and refined_text
            and not _is_meaningful_authoritative_final(refined_text)
        )
        if not refinement.authoritative or rejected_short_text or not refined_text:
            degradation_reason = _refinement_degradation_reason(
                refinement,
                rejected_short_text=rejected_short_text,
            )
            self.interrupted_backfill_state = {
                **self.interrupted_backfill_state,
                "status": "failed",
                "error_class": degradation_reason,
                "updated_at_ms": time.time_ns() // 1_000_000,
            }
            self.provider_metadata["degradation_reasons"].append(degradation_reason)
            self._upsert_live_session(
                self._current_session_streaming_events(),
                [*self._current_degradation_reasons(), "stream_interrupted"],
            )
            return False
        backfilled_event = self._make_backfilled_event(refinement, refined_text, segment_start_ms, segment_end_ms)
        return self._persist_backfilled_event(backfilled_event, segment_start_ms, segment_end_ms)

    def _make_backfilled_event(
        self, refinement: RefinementResult, refined_text: str, segment_start_ms: int, segment_end_ms: int
    ) -> dict[str, Any]:
        segment_id = self._next_endpoint_segment_id()
        self.endpoint_final_count += 1
        self.endpoint_committed_source_text = str(
            self.endpoint_candidate.get("source_text") or self.endpoint_candidate.get("text") or ""
        ).strip()
        self.endpoint_committed_end_ms = segment_end_ms
        backfilled_event = self._normalize_capture_event(
            {
                "event_type": "final",
                "segment_id": segment_id,
                "text": refined_text,
                "normalized_text": self._stream_normalized_text(refined_text),
                "start_ms": segment_start_ms,
                "end_ms": segment_end_ms,
                "received_at_ms": segment_end_ms,
                **_asr_confidence_metadata(
                    self.endpoint_candidate,
                    offline_refinement=True,
                ),
                "authoritative": True,
                "final_source": "local_offline_disconnect_backfill",
                "refinement_status": "backfilled",
                **({"refinement_model_id": refinement.model_id} if refinement.model_id else {}),
                "endpoint_source": "stream_interrupted_offline_refined",
                "source_snapshot_text": self.endpoint_committed_source_text,
                **(
                    {"source_segment_id": self.endpoint_candidate["source_segment_id"]}
                    if self.endpoint_candidate.get("source_segment_id")
                    else {}
                ),
                "projection_reconciled": False,
            }
        )
        backfilled_event.update(_native_pcm_event_identity(self.last_native_frame))
        return backfilled_event

    def _persist_backfilled_event(
        self, backfilled_event: dict[str, Any], segment_start_ms: int, segment_end_ms: int
    ) -> bool:
        self.latest_partials.clear()
        self._reset_segment_audio()
        appended = self._append_accumulated_final(
            backfilled_event,
            getattr(self.recognizer, "_seq", len(self.accumulated_finals) + 1),
        )
        self.interrupted_backfill_state = {
            **self.interrupted_backfill_state,
            "status": "completed",
            "segment_id": str(backfilled_event["segment_id"]),
            "final_source": str(backfilled_event["final_source"]),
            "updated_at_ms": time.time_ns() // 1_000_000,
        }
        if not appended:
            self._upsert_live_session(
                self._current_session_streaming_events(),
                [*self._current_degradation_reasons(), "stream_interrupted"],
            )
            return True
        self._upsert_and_commit_final(
            self._current_session_streaming_events(),
            [*self._current_degradation_reasons(), "stream_interrupted"],
            backfilled_event,
        )
        _log.info(
            "asr.stream.interrupted_tail_backfilled",
            session_id=self.session_id,
            segment_id=backfilled_event["segment_id"],
            start_ms=segment_start_ms,
            end_ms=segment_end_ms,
        )
        return True

    def _backfill_interrupted_tail(self) -> bool:
        try:
            return self._backfill_interrupted_tail_once()
        except Exception as exc:
            self.interrupted_backfill_state = {
                **self.interrupted_backfill_state,
                "schema_version": "transcript_backfill.v1",
                "status": "failed",
                "error_class": type(exc).__name__,
                "updated_at_ms": time.time_ns() // 1_000_000,
            }
            self.provider_metadata["degradation_reasons"].append("offline_refinement_unavailable")
            try:
                self._upsert_live_session(
                    self._current_session_streaming_events(),
                    [*self._current_degradation_reasons(), "stream_interrupted"],
                )
            except Exception:
                pass
            _log.warning(
                "asr.stream.interrupted_tail_backfill_failed",
                session_id=self.session_id,
                error_class=type(exc).__name__,
            )
            raise
