"""Track incremental speech hypotheses and close VAD segments over captured PCM."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Mapping

from meeting_copilot_web_mvp.asr_refiner import (
    ONLINE_ONLY_REFINEMENT_REASON,
    RESOURCE_GUARD_ONLINE_FINAL_REASON,
    WARMING_ONLINE_FINAL_REASON,
    RefinementResult,
)

from .capture import _float32_pcm_duration_ms, _float32_pcm_rms
from .constants import (
    VAD_ENDPOINT_SILENCE_MS,
    VAD_MAX_SEGMENT_GRACE_MS,
    VAD_MAX_SEGMENT_MS,
    VAD_MIN_FINAL_TEXT_CHARS,
    VAD_SILENCE_RMS_THRESHOLD,
)
from .helpers import (
    _asr_confidence_metadata,
    _funasr_source_segment_id,
    _is_meaningful_authoritative_final,
    _merge_incremental_chunk_text,
    _refinement_degradation_reason,
    _uses_online_final_resource_guard,
    _uses_online_final_warming,
)


@dataclass(frozen=True)
class _VadRefinement:
    authoritative: bool
    online_final: bool
    online_policy_final: bool
    online_resource_guard_final: bool
    online_warming_final: bool
    rejected_short_text: bool
    status: str
    reason: str | None

    @property
    def endpoint_source(self) -> str:
        if self.online_policy_final:
            return "server_vad_online_final_resource_policy"
        if self.online_resource_guard_final:
            return "server_vad_online_final_resource_guard"
        if self.online_warming_final:
            return "server_vad_online_final_warming"
        if self.authoritative:
            return "server_vad_offline_refined"
        return "server_vad_refinement_unavailable"


class VadSegmenterMixin:
    def _observe_audio_activity(self, payload: bytes) -> dict[str, Any] | None:
        self.chunk_ms = _float32_pcm_duration_ms(payload)
        if self.audio_active_reported:
            return None
        if _float32_pcm_rms(payload) > VAD_SILENCE_RMS_THRESHOLD:
            self.audio_active_streak_ms += self.chunk_ms
        else:
            self.audio_active_streak_ms = 0
        if self.audio_active_streak_ms < 300:
            return None
        self.audio_active_reported = True
        return {
            "session_id": self.session_id,
            "monotonic_ns": time.monotonic_ns(),
            "active_streak_ms": self.audio_active_streak_ms,
        }

    def _reset_segment_audio(self) -> None:
        self.segment_pcm_buffer.clear()
        self.segment_has_speech = False
        self.segment_voiced_ms = 0.0
        self.segment_speech_start_ms = None
        self.segment_speech_start_offset_bytes = None

    def _current_stream_end_ms(self) -> int:
        return int(round(self.stream_elapsed_ms))

    def _next_endpoint_segment_id(self) -> str:
        return f"vad_endpoint_{self.endpoint_final_count + 1:03d}"

    def _incremental_endpoint_projection(self, source_text: str) -> tuple[str, bool]:
        source = str(source_text or "").strip()
        if self.segment_snapshots:
            return source, False
        previous = str(self.endpoint_committed_source_text or "").strip()
        if not source:
            return "", False
        if not previous:
            return source, False
        if source == previous or previous.startswith(source):
            return "", False
        if source.startswith(previous):
            return source[len(previous) :].strip(), False
        common_prefix = 0
        for previous_char, source_char in zip(previous, source):
            if previous_char != source_char:
                break
            common_prefix += 1
        bounded_threshold = max(2, min(len(previous), len(source)) // 2)
        if common_prefix >= bounded_threshold:
            return source[common_prefix:].strip(), True
        max_overlap = min(len(previous), len(source))
        for overlap in range(max_overlap, 0, -1):
            if previous[-overlap:] == source[:overlap]:
                return source[overlap:].strip(), True
        return source, True

    def _incremental_endpoint_text(self, source_text: str) -> str:
        return self._incremental_endpoint_projection(source_text)[0]

    def _to_endpoint_partial(self, ev: dict[str, Any]) -> dict[str, Any]:
        source_text = str(ev.get("text") or "").strip()
        source_segment_id = _funasr_source_segment_id(self.session_id, ev)
        display_text, projection_reconciled = self._incremental_endpoint_projection(source_text)
        return {
            **ev,
            "segment_id": self._next_endpoint_segment_id(),
            **({"source_segment_id": source_segment_id} if source_segment_id else {}),
            "source_snapshot_text": source_text,
            "text": display_text,
            "normalized_text": self._stream_normalized_text(display_text) if display_text else "",
            "projection_reconciled": projection_reconciled,
            "start_ms": self.endpoint_committed_end_ms,
        }

    def _track_endpoint_candidate(
        self,
        source_ev: dict[str, Any],
        display_ev: dict[str, Any],
    ) -> dict[str, Any] | None:
        if source_ev.get("event_type") != "partial":
            return None
        semantics = str(
            source_ev.get("partial_semantics")
            or display_ev.get("partial_semantics")
            or ""
        ).strip().casefold()
        source_text = str(source_ev.get("text") or "").strip()
        text = str(display_ev.get("text") or "").strip()
        if semantics == "incremental_chunk":
            return self._track_incremental_candidate(display_ev, source_text, text)
        if (
            semantics == "terminal_snapshot"
            and str(self.endpoint_candidate.get("partial_semantics") or "").casefold()
            == "incremental_chunk"
            and self.endpoint_candidate.get("text")
        ):
            # The worker's terminal event repeats only its latest decoded
            # chunk.  It closes the stream but must not replace the complete
            # segment-local accumulator built from preceding chunks.
            accumulated_text = str(self.endpoint_candidate["text"])
            return {
                **display_ev,
                "segment_id": str(
                    self.endpoint_candidate.get("segment_id")
                    or display_ev.get("segment_id")
                    or self._next_endpoint_segment_id()
                ),
                "text": accumulated_text,
                "source_snapshot_text": accumulated_text,
                "normalized_text": self._stream_normalized_text(accumulated_text),
                "projection_reconciled": False,
                "partial_semantics": "terminal_snapshot",
            }
        if len(text) < (2 if self.segment_snapshots else VAD_MIN_FINAL_TEXT_CHARS):
            return None
        self.endpoint_candidate = {
            "text": text,
            "source_text": source_text or text,
            "segment_id": (
                str(display_ev.get("segment_id") or self._next_endpoint_segment_id())
                if self.is_funasr_realtime
                else self._next_endpoint_segment_id()
            ),
            "start_ms": int(display_ev.get("start_ms") or self.endpoint_committed_end_ms),
            "end_ms": int(display_ev.get("end_ms") or self._current_stream_end_ms()),
            **_asr_confidence_metadata(display_ev),
            **({"source_segment_id": display_ev["source_segment_id"]} if display_ev.get("source_segment_id") else {}),
            "projection_reconciled": bool(display_ev.get("projection_reconciled")),
            **({"partial_semantics": semantics} if semantics else {}),
        }
        return display_ev

    def _track_incremental_candidate(
        self, display_ev: dict[str, Any], source_text: str, text: str
    ) -> dict[str, Any] | None:
        # Only the worker's explicit protocol contract opts into joining
        # chunks.  Cumulative snapshots and terminal snapshots continue
        # to replace the candidate as before.
        previous = (
            str(self.endpoint_candidate.get("source_text") or "").strip()
            if str(self.endpoint_candidate.get("partial_semantics") or "").casefold()
            == "incremental_chunk"
            else ""
        )
        merged_source = _merge_incremental_chunk_text(previous, source_text or text)
        if not merged_source:
            return None
        segment_id = str(
            self.endpoint_candidate.get("segment_id")
            or display_ev.get("segment_id")
            or self._next_endpoint_segment_id()
        )
        merged_event = {
            **display_ev,
            "event_type": "partial",
            "segment_id": segment_id,
            "text": merged_source,
            "source_snapshot_text": merged_source,
            "normalized_text": self._stream_normalized_text(merged_source),
            # This is a segment-local hypothesis, not a cumulative
            # transcript snapshot.  Canonical projection must not trim
            # already committed segments against it.
            "projection_reconciled": False,
            "partial_semantics": "incremental_chunk",
        }
        self.endpoint_candidate = {
            "text": merged_source,
            "source_text": merged_source,
            "segment_id": segment_id,
            "start_ms": int(
                self.endpoint_candidate.get("start_ms")
                or display_ev.get("start_ms")
                or self.endpoint_committed_end_ms
            ),
            "end_ms": int(display_ev.get("end_ms") or self._current_stream_end_ms()),
            **_asr_confidence_metadata(display_ev),
            **(
                {"source_segment_id": display_ev["source_segment_id"]}
                if display_ev.get("source_segment_id")
                else {}
            ),
            "projection_reconciled": False,
            "partial_semantics": "incremental_chunk",
        }
        return merged_event

    def _clear_endpoint_candidate(self) -> None:
        self.endpoint_candidate = {}
        self.endpoint_silence_ms = 0

    def _has_meaningful_endpoint_tail(
        self,
        candidate: Mapping[str, Any] | None = None,
        *,
        require_persisted_partial: bool = False,
    ) -> bool:
        """Accept synthetic/worker terminal text only when it has a real span."""

        item = candidate if candidate is not None else self.endpoint_candidate
        if require_persisted_partial and not item.get("restored_from_persisted_partial"):
            return False
        text = str(item.get("text") or "").strip()
        start_value = item.get("start_ms")
        end_value = item.get("end_ms")
        start_ms = int(start_value if start_value is not None else self.endpoint_committed_end_ms)
        end_ms = int(end_value if end_value is not None else self._current_stream_end_ms())
        return bool(text) and end_ms - start_ms >= 300

    async def _maybe_vad_endpoint_event(
        self,
        *,
        force_boundary: bool = False,
        online_terminal_boundary: bool = False,
    ) -> dict[str, Any] | None:
        # The online worker can emit a delayed partial after the preceding
        # authoritative final. Do not refine that stale text over a buffer
        # containing only room noise or silence.
        if not self.segment_has_speech:
            return None
        text = str(self.endpoint_candidate.get("text") or "").strip()
        span = self._vad_endpoint_span(force_boundary)
        if span is None:
            return None
        segment_start_ms, end_ms = span
        segment_id = str(self.endpoint_candidate.get("segment_id") or self._next_endpoint_segment_id())
        candidate_source_text = str(self.endpoint_candidate.get("source_text") or text).strip()
        speech_offset = max(0, int(self.segment_speech_start_offset_bytes or 0))
        refinement = await self._run_blocking(
            self.refine_selected_pcm,
            bytes(self.segment_pcm_buffer[speech_offset:]),
        )
        refined_text = refinement.text.strip()
        decision = self._vad_refinement_decision(
            refinement, refined_text, text, online_terminal_boundary, speech_offset
        )
        self._record_vad_refinement(segment_id, refinement, decision)
        if decision.online_final:
            final_text = text
        elif decision.authoritative:
            final_text = refined_text or text
        else:
            final_text = text
        if not final_text:
            return None
        if decision.authoritative:
            # A failed/short refinement must not advance the committed clock;
            # otherwise the following voiced segment inherits a stale boundary.
            self.endpoint_committed_source_text = candidate_source_text
            self.endpoint_committed_end_ms = end_ms
        return self._vad_endpoint_payload(
            decision,
            refinement,
            segment_id,
            final_text,
            segment_start_ms,
            end_ms,
            candidate_source_text,
            force_boundary,
        )

    def _vad_endpoint_span(self, force_boundary: bool) -> tuple[int, int] | None:
        current_end_ms = self._current_stream_end_ms()
        segment_start_ms = int(
            self.segment_speech_start_ms
            if self.segment_speech_start_ms is not None
            else self.endpoint_committed_end_ms
        )
        candidate_duration_ms = max(0, current_end_ms - segment_start_ms)
        reached_natural_endpoint = self.endpoint_silence_ms >= VAD_ENDPOINT_SILENCE_MS
        reached_soft_bounded_endpoint = (
            candidate_duration_ms >= VAD_MAX_SEGMENT_MS
            and self.endpoint_silence_ms > 0
        )
        reached_hard_bounded_endpoint = (
            candidate_duration_ms
            >= VAD_MAX_SEGMENT_MS + VAD_MAX_SEGMENT_GRACE_MS
        )
        if not force_boundary and not (
            reached_natural_endpoint
            or reached_soft_bounded_endpoint
            or reached_hard_bounded_endpoint
        ):
            return None
        # A delayed or overloaded online preview must not block sentence
        # closure. Raw PCM plus VAD is sufficient input for the authoritative
        # offline refiner; online text is only a fallback when it exists.
        end_ms = max(
            segment_start_ms,
            current_end_ms - self.endpoint_silence_ms
            if not force_boundary
            and (reached_natural_endpoint or reached_soft_bounded_endpoint)
            else current_end_ms,
        )
        if end_ms <= segment_start_ms:
            # Do not persist zero-duration finals produced by a delayed worker
            # event or a noise-only VAD boundary.
            return None
        return segment_start_ms, end_ms

    def _vad_refinement_decision(
        self,
        refinement: RefinementResult,
        refined_text: str,
        text: str,
        online_terminal_boundary: bool,
        speech_offset: int,
    ) -> _VadRefinement:
        rejected_short_text = bool(
            refinement.authoritative
            and refined_text
            and not _is_meaningful_authoritative_final(refined_text)
        )
        online_policy_final = self._selected_online_policy_final(
            refinement, text, acknowledged=online_terminal_boundary,
            speech_audio=bool(self.segment_has_speech and self.segment_pcm_buffer[speech_offset:]),
        )
        online_resource_guard_final = _uses_online_final_resource_guard(
            refinement,
            text,
            boundary_acknowledged=online_terminal_boundary,
            has_speech_audio=bool(self.segment_pcm_buffer[speech_offset:]),
        )
        online_warming_final = _uses_online_final_warming(
            refinement,
            text,
            boundary_acknowledged=online_terminal_boundary,
            has_speech_audio=bool(self.segment_pcm_buffer[speech_offset:]),
        )
        online_final = online_policy_final or online_resource_guard_final or online_warming_final
        authoritative = (
            refinement.authoritative and not rejected_short_text
        ) or online_final
        refinement_status = "rejected_short_text" if rejected_short_text else refinement.status
        refinement_reason = "offline_refinement_text_too_short" if rejected_short_text else refinement.reason
        return _VadRefinement(
            authoritative=authoritative,
            online_final=online_final,
            online_policy_final=online_policy_final,
            online_resource_guard_final=online_resource_guard_final,
            online_warming_final=online_warming_final,
            rejected_short_text=rejected_short_text,
            status=refinement_status,
            reason=refinement_reason,
        )

    def _record_vad_refinement(
        self, segment_id: str, refinement: RefinementResult, decision: _VadRefinement
    ) -> None:
        if decision.authoritative:
            self.endpoint_final_count += 1
            self.latest_partials.pop(segment_id, None)
        if decision.online_policy_final:
            self.provider_metadata["degradation_reasons"].append(
                ONLINE_ONLY_REFINEMENT_REASON
            )
        elif decision.online_resource_guard_final:
            self.provider_metadata["degradation_reasons"].append(
                RESOURCE_GUARD_ONLINE_FINAL_REASON
            )
        elif decision.online_warming_final:
            self.provider_metadata["degradation_reasons"].append(WARMING_ONLINE_FINAL_REASON)
        elif not decision.authoritative:
            self.provider_metadata["degradation_reasons"].append(
                _refinement_degradation_reason(
                    refinement,
                    rejected_short_text=decision.rejected_short_text,
                )
            )

    def _vad_endpoint_payload(
        self,
        decision: _VadRefinement,
        refinement: RefinementResult,
        segment_id: str,
        final_text: str,
        segment_start_ms: int,
        end_ms: int,
        candidate_source_text: str,
        force_boundary: bool,
    ) -> dict[str, Any]:
        authoritative = decision.authoritative
        online_final = decision.online_final
        return {
            "event_type": "final" if authoritative else "partial",
            "segment_id": segment_id,
            "text": final_text,
            "start_ms": segment_start_ms,
            "end_ms": end_ms,
            "received_at_ms": end_ms,
            **_asr_confidence_metadata(
                self.endpoint_candidate,
                offline_refinement=authoritative and not online_final,
            ),
            "authoritative": authoritative,
            "final_source": (
                "local_realtime_online_final"
                if online_final
                else "local_offline_refinement"
                if authoritative
                else "online_terminal_partial"
            ),
            "refinement_status": decision.status,
            **({"refinement_model_id": refinement.model_id} if refinement.model_id else {}),
            **({"refinement_reason": decision.reason} if decision.reason else {}),
            "endpoint_source": decision.endpoint_source,
            **({"endpoint_trigger": "client_flush"} if force_boundary else {}),
            **(
                {"partial_semantics": "terminal_snapshot"}
                if not authoritative
                else {}
            ),
            "source_snapshot_text": candidate_source_text,
            **(
                {"source_segment_id": self.endpoint_candidate["source_segment_id"]}
                if self.endpoint_candidate.get("source_segment_id")
                else {}
            ),
            "normalized_text": self._stream_normalized_text(final_text),
            # An authoritative offline refinement is a complete sentence. It
            # must not inherit the online cumulative-partial projection
            # boundary, otherwise canonical projection can replace the full
            # refined text with a short partial prefix.
            "projection_reconciled": bool(
                self.endpoint_candidate.get("projection_reconciled")
                and not authoritative
            ),
        }
