from __future__ import annotations

from typing import Mapping

from ..coach_ui_render_receipt import publication_marker
from .errors import IntelligenceDeadlineExceeded, IntelligenceProjectionError
from .intelligence_context import _intelligence_timing_envelope, _timing_ms


class IntelligenceEventPublicationMixin:
    def _timestamp_intelligence_publication_locked(self, request, publication):
        # Re-sample immediately before the formal applied event. Entity
        # writes above are in this same transaction and therefore roll
        # back if the usefulness window expires while projection runs.
        event_projection_now_ms = self._observe_intelligence_projection_clock(request.now_ms)
        if request.is_local_reflex and isinstance(request.intervention, Mapping):
            valid_until_ms = _timing_ms(request.intervention.get("valid_until_ms"))
            if valid_until_ms is None or valid_until_ms <= event_projection_now_ms:
                raise IntelligenceProjectionError(
                    "local_reflex intervention expired before event projection"
                )
        if (
            publication.deadline_at_ms is not None
            and event_projection_now_ms >= int(publication.deadline_at_ms)
            and not request.late_timeout_audit
        ):
            raise IntelligenceDeadlineExceeded(
                "intelligence response crossed its realtime deadline before event projection"
            )
        request.now_ms = event_projection_now_ms

        # Persist the decision completion and projection clocks on the
        # same row that owns the evidence identity. The applied event and
        # every read model below are then derived from this exact row.
        self._conn.execute(
            "UPDATE jobs SET decision_completed_at_ms = ?, projected_at_ms = ?, "
            "updated_at_ms = ? WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
            (
                _timing_ms(request.decision_completed_at_ms),
                request.now_ms,
                request.now_ms,
                request.job_id,
                request.meeting_id,
            ),
        )
        timing_job_row = self._conn.execute(
            "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
            (request.job_id, request.meeting_id),
        ).fetchone()
        if timing_job_row is None:
            raise IntelligenceProjectionError("intelligence timing job disappeared before projection")
        timing_job = self._job_dict(timing_job_row)
        publication.timing = _intelligence_timing_envelope(timing_job)

    def _append_applied_intelligence_event_locked(self, request, publication):
        self._append_event_locked(
            meeting_id=request.meeting_id,
            event_type="meeting.intelligence.applied",
            aggregate_type="meeting_intelligence",
            aggregate_id=request.job_id,
            occurred_at_ms=request.now_ms,
            idempotency_key=request.event_key,
            payload={
                "job_id": request.job_id,
                "revision_count": publication.revision_count,
                "state_change_count": publication.state_change_count,
                **({"state_projection": publication.state} if publication.state is not None else {}),
                **({"current_attention": publication.attention, "accepted_topic_update": request.topic}
                   if publication.attention is not None else {}),
                **({"current_need": publication.need} if publication.need is not None else {}),
                "follow_up": publication.follow_up,
                "semantic_follow_up": publication.semantic_follow_up,
                "coach_intervention": publication.intervention,
                "coach_decision": publication.decision,
                "work_item": publication.work_item,
                "timing": publication.timing,
                "final_committed_at_ms": publication.timing["final_committed_at_ms"],
                "job_created_at_ms": publication.timing["job_created_at_ms"],
                "job_started_at_ms": publication.timing["job_started_at_ms"],
                "decision_completed_at_ms": publication.timing["decision_completed_at_ms"],
                "projected_at_ms": publication.timing["projected_at_ms"],
                **request.event_context,
                **publication_marker(request.metadata, publication.decision, publication.intervention,
                                     input_version=int(publication.job["input_version"])),
                **(
                    {"event_context": dict(request.event_context)}
                    if request.is_local_reflex
                    else {}
                ),
            },
            correlation_id=request.meeting_id,
            causation_id=request.job_id,
        )

    def _intelligence_publication_result(self, request, publication):
        return {
            "meeting_id": request.meeting_id,
            "job_id": request.job_id,
            "idempotent": False,
            "revision_count": publication.revision_count,
            "state_change_count": publication.state_change_count,
            **({"state_projection": publication.state} if publication.state is not None else {}),
            **({"current_attention": publication.attention, "accepted_topic_update": request.topic}
               if publication.attention is not None else {}),
            **({"current_need": publication.need} if publication.need is not None else {}),
            "follow_up": publication.follow_up,
            "semantic_follow_up": publication.semantic_follow_up,
            "coach_intervention": publication.intervention,
            "coach_decision": publication.decision,
            "work_item": publication.work_item,
            "timing": publication.timing,
            "event_context": (
                dict(request.event_context) if request.is_local_reflex else None
            ),
        }
