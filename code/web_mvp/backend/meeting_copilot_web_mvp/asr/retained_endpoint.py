"""Finish the retained endpoint when the recognizer returns no final event."""

from __future__ import annotations

from typing import Any

from .helpers import _asr_confidence_metadata
from .terminal_refinement import TerminalDecision


class RetainedEndpointMixin:
    def _restore_endpoint_candidate(self) -> None:
        # A reconnect may carry only the persisted online snapshot;
        # restore it as a replaceable endpoint candidate so END can
        # still run offline refinement over the recorded PCM.
        restored_partial = next(reversed(self.latest_partials.values()), None) if self.latest_partials else None
        restored_from_persisted_partial = bool(
            restored_partial and str(restored_partial.get("segment_id") or "") in self.persisted_partial_segment_ids
        )
        if restored_partial is None:
            for persisted_event in reversed(list(self.existing_record.get("events") or [])):
                if persisted_event.get("event_type") not in {"transcript_partial", "transcript_final"}:
                    continue
                payload = dict(persisted_event.get("payload") or {})
                if str(payload.get("text") or payload.get("source_snapshot_text") or "").strip():
                    restored_partial = payload
                    restored_partial.setdefault("event_type", "partial")
                    restored_from_persisted_partial = True
                    break
        if restored_partial is None:
            restored_partial = {}
        self._restore_snapshot(restored_partial, restored_from_persisted_partial)

    def _restore_snapshot(self, restored_partial: dict[str, Any], restored_from_persisted_partial: bool) -> None:
        restored_text = str(restored_partial.get("text") or "").strip()
        restored_source_text = str(restored_partial.get("source_snapshot_text") or restored_text).strip()
        if restored_text:
            self.endpoint_candidate = {
                "text": restored_text,
                "source_text": restored_source_text,
                "segment_id": str(restored_partial.get("segment_id") or self._next_endpoint_segment_id()),
                "start_ms": int(restored_partial.get("start_ms") or self.endpoint_committed_end_ms),
                "end_ms": int(restored_partial.get("end_ms") or self._current_stream_end_ms()),
                "confidence": restored_partial.get("confidence"),
                **(
                    {"confidence_source": str(restored_partial["confidence_source"])}
                    if restored_partial.get("confidence_source")
                    else {}
                ),
                **(
                    {"source_segment_id": restored_partial["source_segment_id"]}
                    if restored_partial.get("source_segment_id")
                    else {}
                ),
                "projection_reconciled": bool(restored_partial.get("projection_reconciled")),
                "restored_from_persisted_partial": restored_from_persisted_partial,
            }

    def _candidate_event(self, decision: TerminalDecision, segment_start_ms: int, end_ms: int) -> dict[str, Any]:
        return {
            "event_type": "final" if decision.authoritative else "partial",
            "segment_id": str(self.endpoint_candidate.get("segment_id") or self._next_endpoint_segment_id()),
            "text": decision.text,
            "normalized_text": self._stream_normalized_text(decision.text),
            "start_ms": segment_start_ms,
            "end_ms": end_ms,
            "received_at_ms": end_ms,
            **_asr_confidence_metadata(self.endpoint_candidate, offline_refinement=decision.authoritative and not decision.online_policy_final),
            **decision.refinement_metadata(),
            "endpoint_source": (
                "end_of_stream_online_final_resource_policy"
                if decision.online_policy_final
                else "end_of_stream_offline_refined"
                if decision.authoritative
                else "end_of_stream_refinement_unavailable"
            ),
            **({"partial_semantics": "terminal_snapshot"} if not decision.authoritative else {}),
            "source_snapshot_text": str(self.endpoint_candidate.get("source_text") or decision.fallback_text),
            **(
                {"source_segment_id": self.endpoint_candidate["source_segment_id"]}
                if self.endpoint_candidate.get("source_segment_id")
                else {}
            ),
        }

    def _merge_terminal_candidate(self, terminal_event, fallback_text, end_ms, newly_appended_finals) -> None:
        self.endpoint_committed_source_text = str(terminal_event.get("source_snapshot_text") or fallback_text).strip()
        self.endpoint_committed_end_ms = end_ms
        source_snapshot = str(terminal_event.get("source_snapshot_text") or "").strip()
        replaced_existing = False
        if source_snapshot and not self.segment_snapshots:
            for index, existing_final in enumerate(self.accumulated_finals):
                existing_source = str(existing_final.get("source_snapshot_text") or "").strip()
                if existing_source and existing_source == source_snapshot:
                    terminal_event = {
                        **terminal_event,
                        "segment_id": str(existing_final.get("segment_id") or terminal_event["segment_id"]),
                    }
                    self.accumulated_finals[index] = self._to_streaming_final(
                        terminal_event,
                        getattr(self.recognizer, "_seq", 0) + 1,
                    )
                    replaced_existing = True
                    break
        if not replaced_existing and self._append_accumulated_final(
            terminal_event,
            getattr(self.recognizer, "_seq", 0) + 1,
        ):
            newly_appended_finals.append(terminal_event)

    async def _finalize_retained_candidate(
        self, normalized_final_events, newly_appended_finals, terminal_boundary_failed: bool
    ) -> bool:
        # The resident worker deliberately emits no authoritative
        # terminal event. END is therefore the final boundary for
        # any speech not already closed by VAD silence.
        decision = await self._decide_terminal_text(
            None, acknowledged=not terminal_boundary_failed and self.finalization_started
        )
        segment_start_ms = int(
            self.segment_speech_start_ms if self.segment_speech_start_ms is not None else self.endpoint_committed_end_ms
        )
        end_ms = max(
            segment_start_ms,
            int(self.endpoint_candidate.get("end_ms") or 0),
            self._current_stream_end_ms(),
        )
        if end_ms <= segment_start_ms:
            self.endpoint_candidate = {}
            self._reset_segment_audio()
            return False
        if decision.authoritative:
            self.endpoint_final_count += 1
        terminal_event = self._candidate_event(decision, segment_start_ms, end_ms)
        terminal_event = self._normalize_capture_event(terminal_event)
        normalized_final_events.append(terminal_event)
        if decision.authoritative:
            self._merge_terminal_candidate(terminal_event, decision.fallback_text, end_ms, newly_appended_finals)
        else:
            self._remember_live_partial(terminal_event)
        self.endpoint_candidate = {}
        self._track_terminal_degradation(decision)
        self._reset_segment_audio()
        return True
