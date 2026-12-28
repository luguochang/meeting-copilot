"""Select and timestamp the last worker hypothesis without changing admission rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from meeting_copilot_web_mvp.asr_refiner import (
    ONLINE_ONLY_REFINEMENT_REASON,
    RESOURCE_GUARD_ONLINE_FINAL_REASON,
    WARMING_ONLINE_FINAL_REASON,
    RefinementResult,
)

from .capture import _native_pcm_event_identity
from .helpers import (
    _asr_confidence_metadata,
    _funasr_source_segment_id,
    _is_meaningful_authoritative_final,
    _refinement_degradation_reason,
    _uses_online_final_resource_guard,
    _uses_online_final_warming,
)


@dataclass(frozen=True)
class TerminalDecision:
    """One END refinement, shared by worker finals and retained partials."""

    refinement: RefinementResult
    fallback_text: str
    text: str
    authoritative: bool
    online_policy_final: bool
    rejected_short_text: bool
    status: str
    reason: str | None
    online_reason: str | None = None

    def refinement_metadata(self) -> dict[str, Any]:
        return {
            "authoritative": self.authoritative,
            "final_source": (
                "local_realtime_online_final"
                if self.online_policy_final
                else "local_offline_refinement"
                if self.authoritative
                else "online_terminal_partial"
            ),
            "refinement_status": self.status,
            **({"refinement_model_id": self.refinement.model_id} if self.refinement.model_id else {}),
            **({"refinement_reason": self.reason} if self.reason else {}),
        }


class TerminalRefinementMixin:
    def _terminal_online_reason(self, refinement, text, event, acknowledged, speech_audio):
        if self._selected_online_policy_final(
            refinement, text, acknowledged=acknowledged, speech_audio=speech_audio,
        ):
            return ONLINE_ONLY_REFINEMENT_REASON
        # A drained X-ASR stream supplies a complete last utterance even without
        # terminal silence. Apply the same capacity rules as an acknowledged VAD
        # boundary, never to a retained draft or a legacy incremental preview.
        if not self.segment_snapshots or not event or event.get("event_type") != "final":
            return None
        evidence = dict(boundary_acknowledged=acknowledged, has_speech_audio=speech_audio)
        if _uses_online_final_resource_guard(refinement, text, **evidence):
            return RESOURCE_GUARD_ONLINE_FINAL_REASON
        if _uses_online_final_warming(refinement, text, **evidence):
            return WARMING_ONLINE_FINAL_REASON
        return None

    async def _decide_terminal_text(self, event: dict[str, Any] | None, *, acknowledged: bool) -> TerminalDecision:
        speech_offset = max(0, int(self.segment_speech_start_offset_bytes or 0))
        refinement = await self._run_blocking(
            self.refine_selected_pcm,
            bytes(self.segment_pcm_buffer[speech_offset:]),
        )
        if event is None:
            fallback_text = str(self.endpoint_candidate.get("text") or "").strip()
        else:
            accumulated_endpoint_text = (
                str(self.endpoint_candidate.get("source_text") or "").strip()
                if str(self.endpoint_candidate.get("partial_semantics") or "").casefold() == "incremental_chunk"
                else ""
            )
            fallback_text = accumulated_endpoint_text or str(event.get("text") or "").strip()
        candidate_refined_text = refinement.text.strip()
        rejected_short_text = bool(
            refinement.authoritative
            and candidate_refined_text
            and not _is_meaningful_authoritative_final(candidate_refined_text)
        )
        online_reason = self._terminal_online_reason(
            refinement, fallback_text, event, acknowledged,
            bool(self.segment_has_speech and self.segment_pcm_buffer[speech_offset:]),
        )
        online_policy_final = online_reason is not None
        authoritative = (refinement.authoritative and not rejected_short_text) or online_policy_final
        refined_text = (
            fallback_text
            if online_policy_final
            else (candidate_refined_text or fallback_text)
            if authoritative
            else fallback_text
        )
        refinement_status = "rejected_short_text" if rejected_short_text else refinement.status
        refinement_reason = "offline_refinement_text_too_short" if rejected_short_text else refinement.reason
        return TerminalDecision(
            refinement,
            fallback_text,
            refined_text,
            authoritative,
            online_policy_final,
            rejected_short_text,
            refinement_status,
            refinement_reason,
            online_reason,
        )

    def _track_terminal_degradation(self, decision: TerminalDecision) -> None:
        if decision.online_reason:
            self.provider_metadata["degradation_reasons"].append(decision.online_reason)
        elif not decision.authoritative:
            self.provider_metadata["degradation_reasons"].append(
                _refinement_degradation_reason(
                    decision.refinement,
                    rejected_short_text=decision.rejected_short_text,
                )
            )

    async def _refine_worker_final(self, ev: dict[str, Any], acknowledged: bool) -> dict[str, Any]:
        # END closes the remaining PCM exactly once, even with zero trailing silence.
        decision = await self._decide_terminal_text(ev, acknowledged=acknowledged)
        ev = {
            **ev,
            **_asr_confidence_metadata(ev, offline_refinement=decision.authoritative and not decision.online_policy_final),
            "event_type": "final" if decision.authoritative else "partial",
            "text": decision.text,
            "source_snapshot_text": decision.fallback_text,
            **decision.refinement_metadata(),
            **({"partial_semantics": "terminal_snapshot"} if not decision.authoritative else {}),
        }
        self._track_terminal_degradation(decision)
        # Keep speech-origin metadata until the terminal event
        # has been timestamped below; reset the segment only
        # after END has consumed this final snapshot.
        self.segment_pcm_buffer.clear()
        return ev

    def _timestamp_worker_final(self, ev: dict[str, Any]) -> dict[str, Any] | None:
        source_text = str(ev.get("source_snapshot_text") or ev.get("text") or "").strip()
        refined_text = str(ev.get("text") or "").strip()
        source_segment_id = _funasr_source_segment_id(self.session_id, ev)
        if not refined_text:
            return None
        segment_start_ms = int(
            self.segment_speech_start_ms if self.segment_speech_start_ms is not None else self.endpoint_committed_end_ms
        )
        end_ms = max(
            segment_start_ms,
            int(ev.get("end_ms") or 0),
            self._current_stream_end_ms(),
        )
        if end_ms <= segment_start_ms:
            return None
        self.endpoint_final_count += 1
        ev = {
            **ev,
            "segment_id": f"vad_endpoint_{self.endpoint_final_count:03d}",
            **({"source_segment_id": source_segment_id} if source_segment_id else {}),
            "source_snapshot_text": source_text,
            "text": refined_text,
            "normalized_text": self._stream_normalized_text(refined_text),
            "projection_reconciled": False,
            "start_ms": segment_start_ms,
            "end_ms": end_ms,
        }
        if ev.get("authoritative") is not False:
            self.endpoint_committed_source_text = source_text
            self.endpoint_committed_end_ms = end_ms
        return ev

    async def _collect_worker_events(
        self, final_events, pending_refinement_audio: bool, terminal_boundary_failed: bool
    ):
        normalized_final_events: list[dict[str, Any]] = []
        newly_appended_finals: list[dict[str, Any]] = []
        for ev in final_events:
            ev = self._normalize_capture_event(ev)
            if self.is_funasr_realtime:
                ev.update(_asr_confidence_metadata(ev))
            ev.update(_native_pcm_event_identity(self.last_native_frame))
            if self.is_funasr_realtime and ev.get("event_type") == "final":
                # FunASR may emit a terminal snapshot even after a VAD
                # endpoint already consumed and cleared the PCM. Do
                # not run the offline worker on an empty buffer and do
                # not turn that stale snapshot into a new partial.
                if not pending_refinement_audio:
                    continue
                ev = await self._refine_worker_final(
                    ev, acknowledged=not terminal_boundary_failed and self.finalization_started
                )
            if ev.get("event_type") == "final" and self.is_funasr_realtime:
                ev = self._timestamp_worker_final(ev)
                if ev is None:
                    continue
            ev = self._normalize_capture_event(ev)
            if ev.get("event_type") == "final" and not self._authoritative_final_has_valid_span(
                ev,
                getattr(self.recognizer, "_seq", len(self.accumulated_finals) + 1),
            ):
                continue
            normalized_final_events.append(ev)
            if ev.get("event_type") == "final":
                if ev.get("text"):
                    if self._append_accumulated_final(ev, getattr(self.recognizer, "_seq", 0) + 1):
                        newly_appended_finals.append(ev)
                else:
                    self.saw_empty_final = True
            elif ev.get("event_type") == "partial":
                self._remember_live_partial(ev)
        if self.is_funasr_realtime and normalized_final_events and pending_refinement_audio:
            self._clear_endpoint_candidate()
            self._reset_segment_audio()
        return normalized_final_events, newly_appended_finals
