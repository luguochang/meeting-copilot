from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .constants import COACH_SOFT_DELIVERY_CUTOFF_MS
from .errors import IntelligenceProjectionError
from .intelligence_context import (
    _LOCAL_REFLEX_EVENT_TYPES,
    _intelligence_event_context,
    _require_local_reflex_provenance,
    _timing_ms,
)
from .validation import _required


@dataclass(slots=True)
class _IntelligenceResponse:
    """Provider response and its server-validated evidence, scoped to one application."""
    meeting_id: str
    job_id: str
    response: Mapping[str, Any]
    now_ms: int
    event_context: Mapping[str, Any]
    is_local_reflex: bool = field(init=False)
    event_key: str = field(init=False)
    revisions: list = field(init=False)
    changes: list = field(init=False)
    topic: Mapping | None = field(init=False)
    follow_up: Mapping | None = field(init=False)
    intervention: Mapping | None = field(init=False)
    decision: Mapping | None = field(init=False)
    document_sources: list = field(init=False)
    input_binding: Mapping = field(init=False)
    late_timeout_audit: bool = field(init=False)
    decision_completed_at_ms: Any = field(init=False)
    metadata: dict = field(init=False)
    participation: bool = field(init=False)
    state_only: bool = field(init=False)
    covered_segments: set[str] = field(init=False)
    check_input_context: Callable = field(init=False, repr=False)


@dataclass(slots=True)
class _IntelligencePublication:
    """Projection values shared across checks, atomic writes and the resulting event."""
    state: dict | None = field(init=False)
    attention: dict | None = field(init=False)
    need: dict | None = field(init=False)
    revision_count: int = field(init=False)
    no_change_revisions: list = field(init=False)
    job: sqlite3.Row | None = field(init=False)
    deadline_at_ms: int | None = field(init=False)
    state_change_count: int = field(init=False)
    current_seq: int = field(init=False)
    timing: dict = field(init=False)
    semantic_follow_up: dict | None = field(init=False)
    intervention: dict | None = field(init=False)
    decision: dict | None = field(init=False)
    work_item: dict | None = field(init=False)
    follow_up: dict | None = field(init=False)


class IntelligenceResponseMixin:
    def apply_intelligence_response(
        self,
        *,
        meeting_id: str,
        job_id: str,
        response: Mapping[str, Any],
        now_ms: int,
        event_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Apply one validated LLM-first response exactly once.

        The response has already passed the provider-facing schema parser. This
        method repeats the evidence check against SQLite because the transcript
        may have changed while the remote request was in flight.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        if not isinstance(response, Mapping):
            raise IntelligenceProjectionError("intelligence response must be an object")
        now_ms = max(0, int(now_ms))
        applied_event_context = _intelligence_event_context(event_context)
        request = _IntelligenceResponse(meeting_id, job_id, response, now_ms, applied_event_context)
        publication = _IntelligencePublication()
        self._read_intelligence_response(request, publication)

        self._prepare_intelligence_delivery_audit(request)

        with self._lock:
            applied_event = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                (request.meeting_id, request.event_key),
            ).fetchone()
            if applied_event is not None:
                return self._idempotent_intelligence_result(request, applied_event)
            self._check_intelligence_bound_sources_locked(request)
            job_row = self._read_intelligence_job_locked(request)
            self._verify_intelligence_job_anchor_locked(request, job_row)
            self._verify_local_reflex_quote_locked(request)

        self._apply_intelligence_paragraph_revisions(publication, request)

        with self._write_transaction():
            already_applied = self._find_applied_intelligence_event_locked(request)
            if already_applied is not None:
                return self._idempotent_intelligence_result(request, already_applied)

            self._check_intelligence_projection_deadline_locked(request, publication)

            self._project_intelligence_discussion_locked(publication, request)

            self._timestamp_intelligence_publication_locked(request, publication)

            self._publish_intelligence_coach_locked(publication, request)
            self._append_applied_intelligence_event_locked(request, publication)
        return self._intelligence_publication_result(request, publication)

    def _read_intelligence_response(self, request, publication):
        request.is_local_reflex = request.event_context["source"] == "local_reflex"
        request.event_key = f"meeting.intelligence.applied:{request.job_id}"
        publication.state = None
        publication.attention = None
        publication.need = None
        request.revisions = request.response.get("paragraph_revisions") or []
        request.changes = request.response.get("state_changes") or []
        request.topic = request.response.get("topic_update")
        request.follow_up = request.response.get("follow_up")
        request.intervention = request.response.get("coach_intervention")
        request.decision = request.response.get("coach_decision")
        request.document_sources = request.response.get("source_evidence") or []
        request.input_binding = request.response.get("input_context") or {}
        if not isinstance(request.input_binding, Mapping):
            raise IntelligenceProjectionError("coach input context must be an object")
        if not isinstance(request.document_sources, list) or len(request.document_sources) > 6 or any(not isinstance(item, Mapping) or item.get("source_type") not in {"document", "meeting_attachment"} for item in request.document_sources):
            raise IntelligenceProjectionError("coach document sources must be a bounded typed array")
        if not isinstance(request.revisions, list) or not isinstance(request.changes, list):
            raise IntelligenceProjectionError("intelligence response arrays are invalid")
        if request.intervention is not None and not isinstance(request.intervention, Mapping):
            raise IntelligenceProjectionError("coach intervention must be an object or null")
        if request.decision is not None and not isinstance(request.decision, Mapping):
            raise IntelligenceProjectionError("coach decision must be an object or null")
        self._validate_local_reflex_response(request)
        if self.semantic_projection_mode == "llm_first" and request.revisions:
            raise IntelligenceProjectionError(
                "transcript revisions must be applied by the independent correction lane"
            )

    def _validate_local_reflex_response(self, request):
        if request.is_local_reflex:
            if request.revisions or request.changes or request.topic is not None or request.follow_up is not None:
                raise IntelligenceProjectionError(
                    "local_reflex may only project a coach decision and intervention"
                )
            if not isinstance(request.decision, Mapping):
                raise IntelligenceProjectionError("local_reflex requires a coach decision")
            _require_local_reflex_provenance(request.decision, field="coach decision")
            local_reflex_kind = str(
                request.decision.get("local_reflex_kind") or ""
            ).strip()
            if local_reflex_kind != request.event_context["local_reflex_kind"]:
                raise IntelligenceProjectionError(
                    "local_reflex decision kind does not match its event context"
                )
            if isinstance(request.intervention, Mapping):
                _require_local_reflex_provenance(
                    request.intervention,
                    field="coach intervention",
                )
                intervention_kind = str(
                    request.intervention.get("local_reflex_kind") or ""
                ).strip()
                event_type = str(
                    request.intervention.get("event_type") or ""
                ).strip()
                if (
                    intervention_kind != local_reflex_kind
                    or _LOCAL_REFLEX_EVENT_TYPES.get(intervention_kind) != event_type
                ):
                    raise IntelligenceProjectionError(
                        "local_reflex kind and coach event type do not match"
                    )
                valid_until_ms = _timing_ms(request.intervention.get("valid_until_ms"))
                if valid_until_ms is None or valid_until_ms <= request.now_ms:
                    raise IntelligenceProjectionError(
                        "local_reflex intervention must have a future valid_until_ms"
                    )
                decision_valid_until_ms = _timing_ms(
                    request.decision.get("valid_until_ms")
                )
                if decision_valid_until_ms != valid_until_ms:
                    raise IntelligenceProjectionError(
                        "local_reflex decision and intervention validity must match"
                    )

    def _suppress_late_coach_intervention(self, request, observed_ms):
        """Turn an intervention that crossed the soft cutoff into silence."""

        if not isinstance(request.decision, Mapping):
            return False
        if str(request.decision.get("status") or "") != "intervention":
            return False
        if (
            str(request.decision.get("runtime_used") or "").strip().lower()
            == "local_reflex"
            and request.decision.get("fallback_error_code")
        ):
            # A deterministic fallback is generated after the failed Pi
            # attempt and is still useful to the user. The Provider result
            # remains recorded as failed; only this local card is exempt
            # from the late-Pi suppression barrier.
            return False
        soft_deadline = _timing_ms(request.decision.get("soft_deadline_at_ms"))
        if soft_deadline is None or int(observed_ms) < soft_deadline:
            return False
        frozen_at_ms = _timing_ms(request.decision.get("frozen_at_ms"))
        origin_ms = frozen_at_ms if frozen_at_ms is not None else soft_deadline - COACH_SOFT_DELIVERY_CUTOFF_MS
        request.intervention = None
        request.decision = {
            **dict(request.decision),
            "status": "timed_out",
            "status_reason": "soft_deadline_exceeded",
            "decision_reason": "本轮未在实时窗口内形成可验证建议，已停止等待；迟到结果不会显示。",
            "delivery_status": "too_late",
            "soft_cutoff_triggered": True,
            "soft_cutoff_elapsed_ms": max(0, int(observed_ms) - origin_ms),
            "soft_timeout_projection_at_ms": int(observed_ms),
            "late_result_discarded": True,
            "fallback_reason": "soft_deadline_exceeded",
        }
        return True

    def _prepare_intelligence_delivery_audit(self, request):
        # Catch a response that was already late before any transaction work.
        # This also makes the hard-deadline exception below recognize the new
        # soft-timeout reason as an intentional audit projection.
        self._suppress_late_coach_intervention(request, request.now_ms)

        # A task-level timeout still needs a durable, user-visible audit row so
        # the UI can explain why no card appeared.  Permit only the empty
        # timeout envelope created by the orchestration layer after the
        # realtime deadline; never allow late semantic entities, revisions or
        # an intervention to bypass the normal deadline barriers below.
        request.late_timeout_audit = (
            isinstance(request.decision, Mapping)
            and str(request.decision.get("status") or "") == "timed_out"
            and str(request.decision.get("fallback_reason") or "")
            in {
                "provider_timeout",
                "deadline_budget_exhausted",
                "soft_deadline_exceeded",
            }
            and request.intervention is None
            and request.follow_up is None
            and request.topic is None
            and not request.revisions
            and not request.changes
        )

        request.decision_completed_at_ms: Any = None
        for candidate in (request.decision, request.intervention, request.response):
            if isinstance(candidate, Mapping) and candidate.get("completed_at_ms") is not None:
                request.decision_completed_at_ms = candidate.get("completed_at_ms")
                break

    def _idempotent_intelligence_result(self, request, event_row):
        payload = json.loads(event_row["payload_json"] or "{}")
        if str(payload.get("source") or "llm_first") != request.event_context["source"]:
            raise IntelligenceProjectionError(
                "intelligence response source conflicts with the applied event"
            )
        return {
            "meeting_id": request.meeting_id,
            "job_id": request.job_id,
            "idempotent": True,
            "revision_count": int(payload.get("revision_count") or 0),
            "state_change_count": int(payload.get("state_change_count") or 0),
            "follow_up": payload.get("follow_up"),
            "semantic_follow_up": payload.get("semantic_follow_up"),
            "coach_intervention": payload.get("coach_intervention"),
            "coach_decision": payload.get("coach_decision"),
            "work_item": payload.get("work_item"),
            "timing": payload.get("timing"),
            "event_context": payload.get("event_context"),
            **({"state_projection": payload["state_projection"]} if "state_projection" in payload else {}),
            **({key: payload[key] for key in ("current_attention", "accepted_topic_update", "current_need") if key in payload}),
        }

    def _observe_intelligence_projection_clock(self, floor_ms):
        observed_ms = max(0, int(floor_ms))
        if self._projection_clock_ms is not None:
            observed_ms = max(observed_ms, int(self._projection_clock_ms()))
        return observed_ms
