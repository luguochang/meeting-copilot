"""Normalize streaming recognizer events and persist accepted transcript updates."""

from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp.native_pcm_protocol import NativePcmFrame

from .capture import _native_pcm_event_identity
from .helpers import _asr_confidence_metadata


class RecognizerEventsMixin:
    def _current_degradation_reasons(self) -> list[str]:
        return self._dedupe(
            [
                *list(self.provider_metadata["degradation_reasons"]),
                *self.readiness_degradation_reasons,
            ]
        )

    def _clear_resolved_refinement_degradation(self) -> None:
        if not self.accumulated_finals:
            return
        unresolved_refinement = any(
            str(partial.get("text") or "").strip()
            and str(partial.get("refinement_status") or "") != "refined"
            and (partial.get("final_source") == "online_terminal_partial" or bool(partial.get("refinement_status")))
            for partial in self.latest_partials.values()
        )
        if unresolved_refinement:
            return
        self.provider_metadata["degradation_reasons"] = [
            reason
            for reason in self.provider_metadata["degradation_reasons"]
            if reason != "offline_refinement_unavailable"
        ]

    def _record_and_recognize_audio_payload(
        self,
        payload: bytes,
        *,
        audio_already_recorded: bool,
        native_frame: NativePcmFrame | None,
    ) -> list[dict[str, Any]]:
        if not audio_already_recorded:
            self._record_audio_payload(payload, native_frame=native_frame)
        if self.diarization_runtime is not None:
            self.diarization_runtime.submit_pcm(payload)
        return self.recognizer.recognize_chunk(payload)

    def _upsert_and_commit_final(
        self,
        streaming_events: list[dict[str, Any]],
        degradation_reasons: list[str],
        committed_final: dict[str, Any],
    ) -> list[dict[str, Any]]:
        live_events = self._upsert_live_session(streaming_events, degradation_reasons)
        self._commit_normalized_final(committed_final)
        return live_events

    def _upsert_and_commit_finals(
        self,
        streaming_events: list[dict[str, Any]],
        degradation_reasons: list[str],
        committed_finals: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        live_events = self._upsert_live_session(streaming_events, degradation_reasons)
        for committed_final in committed_finals:
            self._commit_normalized_final(committed_final)
        return live_events

    def _project_worker_event(self, ev: dict[str, Any], native_frame: NativePcmFrame | None):
        source_ev = self._normalize_capture_event(ev)
        if self.is_funasr_realtime:
            source_ev.update(_asr_confidence_metadata(source_ev))
        source_ev.update(_native_pcm_event_identity(native_frame))
        ev = (
            self._to_endpoint_partial(source_ev)
            if source_ev.get("event_type") == "partial" and self.is_funasr_realtime
            else source_ev
        )
        if ev.get("event_type") == "final" and not self._authoritative_final_has_valid_span(
            ev,
            getattr(self.recognizer, "_seq", len(self.accumulated_finals) + 1),
        ):
            # Do not expose an invalid worker final to the browser when
            # persistence rejects it below.
            return None
        return source_ev, ev

    async def _recognizer_final_events(
        self,
        ev: dict[str, Any],
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not ev.get("text"):
            # Empty terminal snapshots are protocol noise, not
            # user-visible transcript evidence.
            self.saw_empty_final = True
            return ev, []
        if self.is_funasr_realtime:
            # FunASR's terminal event is a model snapshot, not a
            # committed product final. Keep it visible only as a
            # replaceable partial until VAD refinement.
            ev = {
                **ev,
                "event_type": "partial",
                "authoritative": False,
                "partial_semantics": "terminal_snapshot",
                "final_source": "online_terminal_snapshot",
            }
            return ev, [ev]

        outgoing_events = [ev]
        appended_final = self._append_accumulated_final(
            ev,
            getattr(self.recognizer, "_seq", len(self.accumulated_finals) + 1),
        )
        if appended_final:
            live_events = await self._run_blocking(
                self._upsert_and_commit_final,
                self._current_session_streaming_events(),
                self._current_degradation_reasons(),
                ev,
            )
            outgoing_events.extend(self._unsent_realtime_candidate_events(live_events))
        else:
            await self._run_blocking(
                self._upsert_live_session,
                self._current_session_streaming_events(),
                self._current_degradation_reasons(),
            )
            # A duplicate or invalid-span final was rejected by the
            # durable append gate. Do not expose a UI-only final.
            outgoing_events = []
        self._clear_endpoint_candidate()
        return ev, outgoing_events

    def _track_partial(self, source_ev, ev):
        tracked_event = self._track_endpoint_candidate(
            ({**source_ev, "event_type": "partial"} if self.is_funasr_realtime else source_ev),
            ev,
        )
        return tracked_event if tracked_event is not None else ev

    async def _persist_partial_events(self, ev, outgoing_events):
        if self._remember_live_partial(ev):
            live_events = await self._run_blocking(
                self._upsert_live_session,
                self._current_session_streaming_events(),
                self._current_degradation_reasons(),
            )
            outgoing_events.extend(self._unsent_realtime_candidate_events(live_events))
        return outgoing_events
