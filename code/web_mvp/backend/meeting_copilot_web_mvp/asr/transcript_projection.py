"""Restore and maintain the current session's bounded transcript projection."""
from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp.transcript_normalizer import normalize as _normalize_text

from .constants import (
    ASR_CONFIDENCE_SOURCE_LEGACY_UNATTRIBUTED,
    ASR_CONFIDENCE_SOURCE_REALTIME_UNAVAILABLE,
    LIVE_PROJECTION_MAX_FINALS,
    LIVE_PROJECTION_MAX_PARTIALS,
    _log,
)
from .helpers import (
    _asr_confidence_metadata,
    _bound_streaming_projection_events,
    _compact_text,
    _should_queue_stable_partial_candidate,
)


def _refinement_fields(event: dict[str, Any]) -> dict[str, Any]:
    return {
        **({"authoritative": bool(event["authoritative"])} if "authoritative" in event else {}),
        **({"final_source": str(event["final_source"])} if event.get("final_source") else {}),
        **({"refinement_status": str(event["refinement_status"])} if event.get("refinement_status") else {}),
        **({"refinement_reason": str(event["refinement_reason"])} if event.get("refinement_reason") else {}),
    }


class TranscriptProjectionMixin:
    def _stream_normalized_text(
        self,
        text: str,
        existing_normalized_text: Any = None,
    ) -> str:
        if not self.l3_normalize_enabled:
            return text
        return str(existing_normalized_text or _normalize_text(text))

    def _commit_normalized_final(self, event: dict[str, Any]) -> None:
        committed: Any = None
        if self.on_final_committed is not None:
            committed = self.on_final_committed(dict(event))
        if self.diarization_runtime is not None:
            observed = dict(event)
            # The application may namespace microphone/system-audio segment IDs
            # during the durable commit. Use that returned ID for attribution.
            if isinstance(committed, dict) and committed.get("segment_id"):
                observed["segment_id"] = committed["segment_id"]
            self.diarization_runtime.observe_final(observed)

    def _persisted_raw_transcript_events(self) -> list[dict[str, Any]]:
        restored: list[dict[str, Any]] = []
        for event in list(self.existing_record.get("events") or []):
            event_type = str(event.get("event_type") or "")
            if event_type not in {"transcript_partial", "transcript_final"}:
                continue
            payload = dict(event.get("payload") or {})
            raw_source_text = str(
                payload.get("source_snapshot_text") or payload.get("text") or payload.get("normalized_text") or ""
            ).strip()
            text = raw_source_text
            segment_id = str(payload.get("segment_id") or "").strip()
            if not text or not segment_id:
                continue
            authoritative = payload.get("authoritative") is not False
            normalized_text = _normalize_text(raw_source_text) if self.l3_normalize_enabled else raw_source_text
            restored.append(
                {
                    "event_type": (
                        "final"
                        if event_type == "transcript_final" and authoritative
                        else "partial"
                    ),
                    "segment_id": segment_id,
                    "text": text,
                    "normalized_text": normalized_text,
                    "start_ms": int(payload.get("start_ms") or 0),
                    "end_ms": int(payload.get("end_ms") or 0),
                    "received_at_ms": int(event.get("at_ms") or payload.get("end_ms") or 0),
                    "confidence": payload.get("confidence"),
                    "confidence_source": str(
                        payload.get("confidence_source")
                        or (
                            ASR_CONFIDENCE_SOURCE_LEGACY_UNATTRIBUTED
                            if payload.get("confidence") is not None
                            else ASR_CONFIDENCE_SOURCE_REALTIME_UNAVAILABLE
                        )
                    ),
                    **(
                        {"source_segment_id": str(payload["source_segment_id"])}
                        if payload.get("source_segment_id")
                        else {}
                    ),
                    **({"source_snapshot_text": raw_source_text} if raw_source_text else {}),
                    **({"source_track": str(payload["source_track"])} if payload.get("source_track") else {}),
                    **(
                        {"capture_epoch": int(payload["capture_epoch"])}
                        if payload.get("capture_epoch") is not None
                        else {}
                    ),
                    **({"projection_reconciled": True} if payload.get("projection_reconciled") else {}),
                    **_refinement_fields(payload),
                }
            )
        return restored

    def _to_streaming_final(self, ev: dict[str, Any], idx: int) -> dict[str, Any]:
        text = str(ev.get("text") or "")
        return {
            "event_type": "final",
            "segment_id": ev.get("segment_id") or f"real_seg_{idx}",
            "text": text,
            "normalized_text": self._stream_normalized_text(
                text,
                ev.get("normalized_text"),
            ),
            **({"source_segment_id": str(ev["source_segment_id"])} if ev.get("source_segment_id") else {}),
            **({"source_snapshot_text": str(ev["source_snapshot_text"])} if ev.get("source_snapshot_text") else {}),
            **({"source_track": str(ev["source_track"])} if ev.get("source_track") else {}),
            **({"capture_epoch": int(ev["capture_epoch"])} if ev.get("capture_epoch") is not None else {}),
            **({"projection_reconciled": True} if ev.get("projection_reconciled") else {}),
            **_refinement_fields(ev),
            "start_ms": int(ev.get("start_ms") if ev.get("start_ms") is not None else idx * self.chunk_ms),
            "end_ms": int(ev.get("end_ms") if ev.get("end_ms") is not None else (idx + 1) * self.chunk_ms),
            "received_at_ms": int(
                ev.get("received_at_ms")
                if ev.get("received_at_ms") is not None
                else ev.get("end_ms")
                if ev.get("end_ms") is not None
                else idx * self.chunk_ms + self.chunk_ms
            ),
            **_asr_confidence_metadata(ev),
        }

    def _authoritative_final_has_valid_span(self, ev: dict[str, Any], idx: int) -> bool:
        if ev.get("authoritative") is False:
            return True
        normalized_event = self._to_streaming_final(ev, idx)
        start_ms = int(normalized_event["start_ms"])
        end_ms = int(normalized_event["end_ms"])
        if end_ms > start_ms:
            return True
        _log.warning(
            "asr.stream.authoritative_final_rejected_invalid_span",
            session_id=self.session_id,
            segment_id=str(ev.get("segment_id") or ""),
            start_ms=start_ms,
            end_ms=end_ms,
        )
        return False

    def _append_accumulated_final(self, ev: dict[str, Any], idx: int) -> bool:
        if ev.get("authoritative") is False:
            return False
        text = str(ev.get("text") or "").strip()
        if not text:
            return False
        # Every authoritative final must describe real captured audio.  This
        # is the central guard for worker/protocol paths that bypass the VAD
        # endpoint helper; never persist a zero-duration (or reversed) final.
        normalized_event = self._to_streaming_final(ev, idx)
        if not self._authoritative_final_has_valid_span(ev, idx):
            return False
        segment_id = str(ev.get("segment_id") or "").strip()
        source_segment_id = str(ev.get("source_segment_id") or "").strip()
        source_snapshot = str(ev.get("source_snapshot_text") or "").strip()
        capture_epoch = max(0, int(ev.get("capture_epoch") or 0))
        if self.is_funasr_realtime:
            self._discard_superseded_partials(segment_id, source_segment_id, source_snapshot)
        if self.segment_snapshots and segment_id:
            return self._commit_segment_snapshot(normalized_event)
        for existing_index, existing in enumerate(self.accumulated_finals):
            existing_source = str(existing.get("source_snapshot_text") or "").strip()
            same_epoch = max(0, int(existing.get("capture_epoch") or 0)) == capture_epoch
            if same_epoch and (
                (source_snapshot and existing_source == source_snapshot)
                or (not source_snapshot and str(existing.get("text") or "").strip() == text)
            ):
                self.accumulated_finals[existing_index] = normalized_event
                return False
        if self.accumulated_finals:
            previous_text = str(self.accumulated_finals[-1].get("text") or "").strip()
            previous_segment_id = str(self.accumulated_finals[-1].get("segment_id") or "")
            previous_capture_epoch = max(
                0,
                int(self.accumulated_finals[-1].get("capture_epoch") or 0),
            )
            segment_id = str(ev.get("segment_id") or "")
            if text == previous_text and capture_epoch == previous_capture_epoch:
                return False
            if segment_id and segment_id == previous_segment_id:
                self.accumulated_finals[-1] = normalized_event
                return False
        return self._append_bounded_final(normalized_event)

    def _commit_segment_snapshot(self, event: dict[str, Any]) -> bool:
        # Each X-ASR stream describes one utterance. Identical words spoken
        # later belong to a different captured span and must be persisted.
        for index, prior in enumerate(self.accumulated_finals):
            if (
                prior.get("segment_id") == event["segment_id"]
                and prior.get("source_track") == event.get("source_track")
                and int(prior.get("capture_epoch") or 0) == int(event.get("capture_epoch") or 0)
            ):
                self.accumulated_finals[index] = event
                return False
        return self._append_bounded_final(event)

    def _append_bounded_final(self, normalized_event: dict[str, Any]) -> bool:
        self.accumulated_finals.append(normalized_event)
        if len(self.accumulated_finals) > LIVE_PROJECTION_MAX_FINALS:
            del self.accumulated_finals[:-LIVE_PROJECTION_MAX_FINALS]
        return True

    def _discard_superseded_partials(
        self, segment_id: str, source_segment_id: str, source_snapshot: str
    ) -> None:
        for partial_segment_id, partial in list(self.latest_partials.items()):
            partial_source_segment_id = str(partial.get("source_segment_id") or "").strip()
            partial_source_snapshot = str(
                partial.get("source_snapshot_text") or partial.get("text") or ""
            ).strip()
            if (
                (segment_id and partial_segment_id == segment_id)
                or (
                    source_segment_id
                    and partial_source_segment_id
                    and source_segment_id == partial_source_segment_id
                )
                or (
                    source_snapshot
                    and partial_source_snapshot
                    and source_snapshot == partial_source_snapshot
                )
            ):
                self.latest_partials.pop(partial_segment_id, None)

    def _remember_live_partial(self, ev: dict[str, Any]) -> bool:
        if ev.get("event_type") != "partial":
            return False
        text = str(ev.get("text") or "").strip()
        if not text:
            return False
        segment_id = str(ev.get("segment_id") or f"partial_{len(self.latest_partials) + 1:03d}")
        self.persisted_partial_segment_ids.discard(segment_id)
        previous = self.latest_partials.get(segment_id)
        if previous and str(previous.get("text") or "") == text:
            return False
        candidate_eligible = _should_queue_stable_partial_candidate(text, ev)
        partial_record = {
            "event_type": "partial",
            "segment_id": segment_id,
            "text": text,
            **({"normalized_text": ev["normalized_text"]} if ev.get("normalized_text") else {}),
            **({"source_segment_id": ev["source_segment_id"]} if ev.get("source_segment_id") else {}),
            **({"source_snapshot_text": ev["source_snapshot_text"]} if ev.get("source_snapshot_text") else {}),
            **({"projection_reconciled": True} if ev.get("projection_reconciled") else {}),
            **_refinement_fields(ev),
            "start_ms": int(ev.get("start_ms") or 0),
            "end_ms": int(ev.get("end_ms") or self._current_stream_end_ms()),
            "received_at_ms": int(
                ev.get("received_at_ms")
                if ev.get("received_at_ms") is not None
                else ev.get("end_ms")
                if ev.get("end_ms") is not None
                else self._current_stream_end_ms()
            ),
            **_asr_confidence_metadata(ev),
            **({"candidate_eligible": True, "candidate_source": "stable_partial"} if candidate_eligible else {}),
        }
        if (
            previous
            and previous.get("candidate_eligible")
            and not candidate_eligible
            and len(_compact_text(text)) < len(_compact_text(str(previous.get("text") or "")))
        ):
            tail_segment_id = f"{segment_id}_live_tail"
            self.latest_partials.pop(tail_segment_id, None)
            self.latest_partials[tail_segment_id] = {
                **partial_record,
                "segment_id": tail_segment_id,
            }
            while len(self.latest_partials) > LIVE_PROJECTION_MAX_PARTIALS:
                self.latest_partials.pop(next(iter(self.latest_partials)))
            return True
        self.latest_partials.pop(segment_id, None)
        self.latest_partials[segment_id] = partial_record
        while len(self.latest_partials) > LIVE_PROJECTION_MAX_PARTIALS:
            self.latest_partials.pop(next(iter(self.latest_partials)))
        return True

    def _current_session_streaming_events(self) -> list[dict[str, Any]]:
        events, _dropped = _bound_streaming_projection_events(
            [*self.latest_partials.values(), *self.accumulated_finals]
        )
        return events
