from __future__ import annotations

import json
from typing import Any, Mapping

from ..coach_lifecycle import coach_decision_replaces_prior_intervention
from ..knowledge_context import source_evidence_state
from .constants import COACH_SOFT_DELIVERY_CUTOFF_MS
from .errors import IntelligenceEvidenceSuperseded
from .intelligence_context import _timing_ms
from .projection_utils import _json_dump

_FOLLOW_UP_PROVENANCE_FIELDS = (
    'provenance_version',
    'origin',
    'local_reflex_kind',
    'run_id',
    'decision_id',
    'evidence_revision',
    'status',
    'status_reason',
    'decision_reason',
    'runtime_requested',
    'runtime_used',
    'pi_provider_attempted',
    'fallback_error_code',
    'fallback_reason',
    'created_at_ms',
    'first_token_at_ms',
    'completed_at_ms',
    'projected_at_ms',
    'dropped_at_ms',
    'ttft_ms',
    'decision_latency_ms',
    'deadline_at_ms',
    'soft_deadline_at_ms',
    'soft_cutoff_elapsed_ms',
    'soft_timeout_projection_at_ms',
    'delivery_status',
    'late_result_discarded',
    'valid_until_ms',
    'frozen_at_ms',
    'proposal_contract',
    'lifecycle_action',
    'supersedes_decision_id',
    'superseded_by',
    'coach_profile',
    'analysis_kind',
    'proposal_type',
    'topic_id',
    'analysis_basis_revision',
    'supporting_facts',
    'assumptions',
    'material_context',
)


class IntelligenceCoachPublicationMixin:
    def _publish_intelligence_coach_locked(self, publication, request):
        self._prepare_intelligence_coach_payloads_locked(publication, request)
        self._stamp_soft_timeout_decision(publication, request)
        self._link_prior_coach_intervention_locked(publication, request)
        self._project_coach_work_item_locked(publication, request)
        self._project_intelligence_follow_up(publication, request)
        self._bind_published_coach_sources_locked(request, publication)

    def _prepare_intelligence_coach_payloads_locked(self, publication, request):
        publication.semantic_follow_up = dict(request.follow_up) if isinstance(request.follow_up, Mapping) else None
        if request.intervention is not None and request.response.get("host_evidence"):
            self._validate_host_coach_evidence_locked(
                request.meeting_id, request.response["host_evidence"], request.intervention,
            )
        publication.intervention = (
            dict(request.intervention) if isinstance(request.intervention, Mapping) else None
        )
        publication.decision = dict(request.decision) if isinstance(request.decision, Mapping) else None
        for ui_candidate in (publication.intervention, publication.decision):
            if ui_candidate is not None:
                for ui_key in ("ui_render_receipt", "ui_render_measurement_version", "ui_render_input_version"):
                    ui_candidate.pop(ui_key, None)
        if request.participation and not request.state_only:
            # Coverage describes this job's actual frozen initial packet.
            # Model output and a later GET must never replace that history.
            frozen_material_context = json.loads(_json_dump(request.metadata.get("material_context") or {}))
            if publication.decision is not None:
                publication.decision["material_context"] = frozen_material_context
            if publication.intervention is not None:
                publication.intervention["material_context"] = json.loads(_json_dump(frozen_material_context))

    def _stamp_soft_timeout_decision(self, publication, request):
        if (
            publication.decision is not None
            and str(publication.decision.get("status") or "") == "timed_out"
            and str(publication.decision.get("status_reason") or "")
            == "soft_deadline_exceeded"
        ):
            soft_deadline = _timing_ms(publication.decision.get("soft_deadline_at_ms"))
            if soft_deadline is not None:
                frozen_at_ms = _timing_ms(publication.decision.get("frozen_at_ms"))
                origin_ms = frozen_at_ms if frozen_at_ms is not None else soft_deadline - COACH_SOFT_DELIVERY_CUTOFF_MS
                publication.decision["soft_timeout_projection_at_ms"] = request.now_ms
                publication.decision["soft_cutoff_elapsed_ms"] = max(
                    0,
                    request.now_ms - origin_ms,
                )
            publication.decision["delivery_status"] = "too_late"
            publication.decision["soft_cutoff_triggered"] = True
            publication.decision["late_result_discarded"] = bool(
                publication.decision.get("late_result_discarded", True)
            )

    def _link_prior_coach_intervention_locked(self, publication, request):
        if publication.decision is not None:
            decision_id = str(publication.decision.get("decision_id") or "").strip()
            if decision_id:
                replaces_prior = coach_decision_replaces_prior_intervention(
                    {
                        "coach_decision": publication.decision,
                        "coach_intervention": publication.intervention,
                    },
                    publication.decision,
                )
                lifecycle_previous_id = str(
                    publication.decision.get(
                        "lifecycle_refresh_previous_decision_id"
                    )
                    or ""
                ).strip()
                previous_decision = (
                    self._latest_active_coach_intervention_decision_locked(
                        request.meeting_id,
                        excluding_decision_id=decision_id,
                    )
                    if replaces_prior and not lifecycle_previous_id
                    else None
                )
                previous_decision_id = (
                    lifecycle_previous_id
                    or (
                        str(previous_decision.get("decision_id") or "").strip()
                        if previous_decision is not None
                        else ""
                    )
                )
                publication.decision["supersedes_decision_id"] = (
                    previous_decision_id or None
                    if replaces_prior
                    else None
                )
                publication.decision.setdefault("superseded_by", None)
                if publication.intervention is not None:
                    publication.intervention["supersedes_decision_id"] = (
                        previous_decision_id or None
                    )
                    publication.intervention.setdefault("superseded_by", None)

    def _project_coach_work_item_locked(self, publication, request):
        if publication.intervention is not None:
            publication.intervention["source_evidence"] = list(request.document_sources)
            publication.intervention["projected_at_ms"] = request.now_ms
            publication.intervention["dropped_at_ms"] = None
        if publication.decision is not None:
            publication.decision["projected_at_ms"] = request.now_ms
            publication.decision["dropped_at_ms"] = None
            # Keep the durable evidence-to-projection chain attached to
            # the formal decision itself. Consumers that only persist or
            # transport ``coach_decision`` can still audit latency without
            # reconstructing it from the surrounding event.
            publication.decision["timing"] = dict(publication.timing)
            for key in (
                "final_committed_at_ms",
                "job_created_at_ms",
                "job_started_at_ms",
                "decision_completed_at_ms",
                "projected_at_ms",
            ):
                publication.decision[key] = publication.timing[key]
        publication.work_item = None
        if publication.decision is not None:
            publication.work_item = self._upsert_agent_work_item_locked(
                meeting_id=request.meeting_id,
                job_id=request.job_id,
                decision=publication.decision,
                intervention=publication.intervention,
                now_ms=request.now_ms,
                current_seq=publication.current_seq,
                fallback_segment_id=str(publication.job["evidence_segment_id"]),
            )
            publication.decision["work_item_id"] = publication.work_item["work_item_id"]
            publication.decision["work_item_state"] = publication.work_item["state"]
            publication.decision["work_item_version"] = publication.work_item["version"]
            if publication.intervention is not None:
                publication.intervention["work_item_id"] = publication.work_item["work_item_id"]
                publication.intervention["work_item_state"] = publication.work_item["state"]
                publication.intervention["work_item_version"] = publication.work_item["version"]

    def _project_intelligence_follow_up(self, publication, request):
        publication.follow_up = (
            {
                "question": str(
                    publication.intervention.get("say_this")
                    or publication.intervention.get("recommendation")
                    or ""
                ),
                "say_this": str(
                    publication.intervention.get("say_this")
                    or publication.intervention.get("recommendation")
                    or ""
                ),
                "reason": str(
                    publication.intervention.get("why_now")
                    or publication.intervention.get("reason")
                    or ""
                ),
                "why_now": str(
                    publication.intervention.get("why_now")
                    or publication.intervention.get("reason")
                    or ""
                ),
                "evidence_segment_ids": list(
                    publication.intervention.get("evidence_segment_ids") or []
                ),
                "evidence_quote": str(publication.intervention.get("evidence_quote") or ""),
                "source_evidence": list(request.document_sources),
                "trigger_type": publication.intervention.get("trigger_type") or (publication.decision or {}).get("trigger_type"),
                "urgency": str(publication.intervention.get("urgency") or "medium"),
                "coach_event_type": str(publication.intervention.get("event_type") or ""),
                "title": str(publication.intervention.get("title") or ""),
                "confidence": publication.intervention.get("confidence"),
                **{
                    key: publication.intervention[key]
                    for key in _FOLLOW_UP_PROVENANCE_FIELDS
                    if publication.intervention.get(key) is not None
                },
            }
            if publication.intervention is not None
            else None
        )
        if publication.intervention is None and publication.decision is None:
            # Preserve the pre-provenance event contract for callers that
            # still submit only the semantic follow-up. New production
            # responses always include an explicit coach decision, so the
            # two lanes remain distinguishable there.
            publication.follow_up = publication.semantic_follow_up

    def _bind_published_coach_sources_locked(self, request, publication):
        if request.document_sources and source_evidence_state(self._conn, request.meeting_id, request.document_sources) != "valid":
            raise IntelligenceEvidenceSuperseded("coach document source changed during projection")
        if request.input_binding and request.check_input_context(self._conn, request.meeting_id, request.input_binding) != "valid":
            raise IntelligenceEvidenceSuperseded("coach project state or memory changed during projection")
        if (request.document_sources or request.input_binding) and publication.decision is not None and publication.intervention is not None:
            publication.decision["source_evidence"] = list(request.document_sources)
            self._conn.execute(
                "INSERT INTO coach_source_bindings(meeting_id,decision_id,job_id,source_evidence_json,input_context_json,payload_json,created_at_ms) VALUES(?,?,?,?,?,?,?)",
                (request.meeting_id, publication.decision["decision_id"], request.job_id, json.dumps(request.document_sources, ensure_ascii=False), json.dumps(request.input_binding, ensure_ascii=False), json.dumps(publication.decision, ensure_ascii=False), request.now_ms),
            )

    def _latest_active_coach_intervention_decision_locked(
        self,
        meeting_id: str,
        *,
        excluding_decision_id: str,
    ) -> dict[str, Any] | None:
        rows = self._conn.execute(
            "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
            "AND type = 'meeting.intelligence.applied' ORDER BY seq DESC LIMIT 64",
            (meeting_id,),
        ).fetchall()
        superseded_decision_ids: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload_json"] or "{}")
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping):
                continue
            if coach_decision_replaces_prior_intervention(payload, decision):
                superseded_id = str(
                    decision.get("supersedes_decision_id") or ""
                ).strip()
                if superseded_id:
                    superseded_decision_ids.add(superseded_id)
            decision_id = str(decision.get("decision_id") or "").strip()
            intervention = payload.get("coach_intervention")
            if (
                decision_id
                and decision_id != excluding_decision_id
                and decision_id not in superseded_decision_ids
                and isinstance(intervention, Mapping)
                and str(decision.get("status") or "") == "intervention"
                and str(decision.get("lifecycle_action") or "") == "retain"
            ):
                return dict(decision)
        return None
