from __future__ import annotations

from typing import Any, Mapping

from meeting_copilot_web_mvp import asr_stream
from meeting_copilot_web_mvp.v2_persistence import MAX_EVENT_PAGE_LIMIT

from .app_constants import FORMAL_REALTIME_AI_EVENT_TYPES
from .provider_policy import _valid_host_coach_source_retraction


class FormalEventsMixin:
    def _all_v2_formal_events(self, meeting_id: str) -> list[dict[str, Any]]:
        if self.v2_persistence is None:
            return []

        def is_pi_silent_terminal(event: Mapping[str, Any]) -> bool:
            """Keep explicit no-call Pi outcomes visible for explainable silence.

            A circuit/deadline/reservation decision is still a formal coach
            event even though it must not claim a Provider call. Require the
            complete negative provenance tuple and a non-retaining lifecycle
            action so a malformed or accidentally empty semantic event cannot
            become a user-visible decision.
            """

            payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
            decision = payload.get("coach_decision")
            if not isinstance(decision, Mapping):
                return False
            return bool(
                payload.get("source") == "llm_first"
                and decision.get("origin") == "pi"
                and str(decision.get("status") or "")
                in {"protected_silent", "timed_out", "failed", "stale", "not_triggered"}
                and decision.get("pi_provider_attempted") is False
                and decision.get("llm_called") is False
                and decision.get("llm_call_status") == "not_called"
                and str(decision.get("lifecycle_action") or "") == "deprioritize"
                and str(decision.get("decision_id") or "").strip()
                and str(decision.get("status_reason") or "").strip()
            )

        return self._list_formal_event_pages(meeting_id, is_pi_silent_terminal)

    def _list_formal_event_pages(self, meeting_id, is_pi_silent_terminal):
        cursor = 0
        formal_events: list[dict[str, Any]] = []
        while True:
            page = self.v2_persistence.list_event_page(
                meeting_id,
                after_seq=cursor,
                limit=MAX_EVENT_PAGE_LIMIT,
            )
            decorated = [self._decorate_v2_formal_event(event) for event in page["events"]]
            formal_events.extend(
                event
                for event in decorated
                if event.get("type") in FORMAL_REALTIME_AI_EVENT_TYPES
                and (
                    (
                        (event.get("payload") or {}).get("llm_called") is True
                        and (event.get("payload") or {}).get("source") == "llm_first"
                    )
                    or is_pi_silent_terminal(event)
                    or _valid_host_coach_source_retraction(event)
                    or self._valid_local_reflex_event_payload(event.get("payload")) is not None
                )
            )
            if not page["has_more"]:
                break
            next_cursor = int(page["next_after_seq"])
            if next_cursor <= cursor:
                break
            cursor = next_cursor
        return formal_events

    def _purge_legacy_meeting_projection(self, meeting_id: str, deletion_scope: str) -> None:
        """Keep compatibility repositories inside the same privacy boundary as V2."""

        if self.v2_persistence is not None and deletion_scope in {"derived", "transcript", "all"}:
            for job in self.v2_persistence.list_jobs(meeting_id=meeting_id):
                if str(job.get("status") or "") not in {
                    "pending",
                    "running",
                    "retry_wait",
                }:
                    continue
                try:
                    self.pipeline_traces.record_cancelled(str(job["id"]))
                except KeyError:
                    pass
        if deletion_scope == "all":
            try:
                self.asr_live_repo.delete(meeting_id)
            except KeyError:
                pass
            try:
                self.repo.delete(meeting_id)
            except KeyError:
                pass
        else:
            self._scrub_legacy_meeting_projection(deletion_scope, meeting_id)
        if deletion_scope in {"recording", "all"}:
            asr_stream.clear_session_hotwords(meeting_id)

    def _scrub_legacy_meeting_projection(self, deletion_scope, meeting_id):
        def scrub(existing: dict[str, Any]) -> dict[str, Any]:
            scrubbed = dict(existing)
            if deletion_scope in {"derived", "transcript"}:
                for key in (
                    "approach_cards",
                    "auto_suggestion",
                    "llm_execution_runs",
                    "minutes",
                    "realtime_intelligence",
                    "realtime_transcript_correction",
                    "suggestion_cards",
                ):
                    scrubbed.pop(key, None)
                if deletion_scope == "derived":
                    scrubbed["events"] = [
                        event
                        for event in list(scrubbed.get("events") or [])
                        if str(event.get("event_type") or "")
                        not in {
                            "suggestion_card",
                            "transcript_revision",
                        }
                    ]
            if deletion_scope == "transcript":
                scrubbed["events"] = []
                for key in ("asr_semantic_quality", "post_meeting_asr_profile"):
                    scrubbed.pop(key, None)
            if deletion_scope == "recording":
                scrubbed.pop("audio", None)
            return scrubbed

        try:
            self.asr_live_repo.update(meeting_id, scrub)
        except KeyError:
            pass
