from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from .coach_prompt import _coach_candidate_evidence_paragraphs
from .prompts import realtime_intelligence_idempotency_key
from .request import RealtimeIntelligenceRequest
from .responses import CoachIntervention
from .rules import _COACH_DECISION_STATUSES, _COACH_ORIGINS, COACH_PROVENANCE_VERSION


def _coach_run_id(request: RealtimeIntelligenceRequest) -> str:
    """Return a stable ID for one coach evaluation input.

    The application owns job IDs.  This ID instead identifies the bounded
    evidence/state input so diagnostics and projections can correlate a coach
    decision before an application job has been persisted.
    """

    canonical = {
        "intelligence_input": realtime_intelligence_idempotency_key(request),
        "candidate_evidence": [
            {"id": item.id, "revision": item.revision, "text": item.text}
            for item in _coach_candidate_evidence_paragraphs(request)
        ],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"realtime-intelligence:{digest[:40]}:coach"


def _coach_evidence_revision(request: RealtimeIntelligenceRequest) -> str:
    """Return an opaque version for the exact transcript batch the coach evaluated."""

    canonical = {
        "state_revision": request.state_revision,
        "new_paragraphs": [
            {"id": item.id, "revision": item.revision, "text": item.text}
            for item in request.new_paragraphs
        ],
        "candidate_evidence": [
            {"id": item.id, "revision": item.revision, "text": item.text}
            for item in _coach_candidate_evidence_paragraphs(request)
        ],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"coach-evidence:{request.state_revision}:{digest[:24]}"


def _coach_decision_id(
    *,
    request: RealtimeIntelligenceRequest,
    origin: str,
    status: str,
    intervention: CoachIntervention | None,
) -> str:
    """Return an opaque ID for the exact decision, including protected silence."""

    canonical = {
        "run_id": _coach_run_id(request),
        "origin": origin,
        "status": status,
        "intervention": intervention.to_dict() if intervention is not None else None,
    }
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"coach-decision:{digest[:32]}"


def _default_coach_silent_reason(*, status: str) -> str:
    if status == "not_triggered":
        return "当前输入未达到实时教练触发门槛，未启动教练判断。"
    if status == "stale":
        return "本轮建议只引用了过期证据，已避免重复提醒。"
    if status == "timed_out":
        return "实时教练本轮超出响应预算，已保持静默。"
    if status == "failed":
        return "实时教练本轮未能形成可靠建议，已保持静默。"
    return "本轮信息不足以形成高置信度、可立即执行的建议，已保持静默。"


def _provenance_status_reason(result, status_reason, resolved_status):
    existing_status_reason = str(result.get("status_reason") or "").strip() or None
    resolved_status_reason = (
        status_reason
        or existing_status_reason
        or (
            "intervention_submitted"
            if resolved_status == "intervention"
            else "trigger_gate"
            if resolved_status == "not_triggered"
            else "stale_evidence"
            if resolved_status == "stale"
            else "provider_timeout"
            if resolved_status == "timed_out"
            else "runtime_failure"
            if resolved_status == "failed"
            else "no_actionable_intervention"
        )
    )
    return resolved_status_reason

def _with_coach_provenance(
    result: Mapping[str, Any],
    *,
    request: RealtimeIntelligenceRequest,
    origin: str,
    status: str | None = None,
    status_reason: str | None = None,
    provider_lane: str = "realtime",
) -> dict[str, Any]:
    """Attach the routed-coach audit contract without removing legacy fields."""

    if origin not in _COACH_ORIGINS:
        raise ValueError("coach origin is unsupported")
    existing_status = str(result.get("status") or "").strip()
    resolved_status = (
        status or existing_status or ("intervention" if result.get("intervention") is not None else "protected_silent")
    )
    if resolved_status not in _COACH_DECISION_STATUSES:
        raise ValueError("coach decision status is unsupported")
    intervention = result.get("intervention")
    if intervention is not None and not isinstance(intervention, CoachIntervention):
        raise TypeError("coach result intervention must be a CoachIntervention or None")
    if resolved_status == "intervention" and intervention is None:
        raise ValueError("an intervention status requires a CoachIntervention")
    if resolved_status != "intervention" and intervention is not None:
        raise ValueError("a non-intervention status cannot contain a CoachIntervention")
    decision_reason = str(result.get("decision_reason") or "").strip()[:160] or None
    if resolved_status != "intervention" and decision_reason is None:
        decision_reason = _default_coach_silent_reason(status=resolved_status)
    resolved_status_reason = _provenance_status_reason(result, status_reason, resolved_status)
    return {
        **dict(result),
        "provenance_version": COACH_PROVENANCE_VERSION,
        "run_id": _coach_run_id(request),
        "decision_id": _coach_decision_id(
            request=request,
            origin=origin,
            status=resolved_status,
            intervention=result.get("intervention"),
        ),
        "evidence_revision": _coach_evidence_revision(request),
        "provider_lane": str(provider_lane or "realtime"),
        "origin": origin,
        "status": resolved_status,
        "status_reason": resolved_status_reason,
        "decision_reason": decision_reason,
    }


def build_realtime_coach_provenance_decision(
    *,
    request: RealtimeIntelligenceRequest,
    origin: str,
    status: str,
    status_reason: str | None = None,
    decision_reason: str | None = None,
    intervention: CoachIntervention | None = None,
) -> dict[str, Any]:
    """Build a coach decision when app orchestration does not run a provider.

    This public helper is for trigger-gate and exception paths. It intentionally
    shares the same run, decision, and evidence IDs as completed coach runners,
    while avoiding wall-clock fields so retries remain comparable.
    """

    if not isinstance(request, RealtimeIntelligenceRequest):
        raise TypeError("request must be a RealtimeIntelligenceRequest")
    return _with_coach_provenance(
        {"intervention": intervention, "decision_reason": decision_reason},
        request=request,
        origin=origin,
        status=status,
        status_reason=status_reason,
    )
