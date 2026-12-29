from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, Mapping, Sequence

from meeting_copilot_web_mvp.pi_coach_runtime import PiCoachSidecar, build_pi_coach_request

from .claim_scope import _mark_participation_unknown_assumptions
from .coach_response import parse_realtime_coach_response
from .paragraphs import IntelligenceParagraph
from .pi_repairs import (
    _ground_pi_deep_intervention,
    _ground_pi_intervention_reason,
    _normalize_pi_quantity_reference,
)
from .provenance import _coach_run_id, _with_coach_provenance
from .request import RealtimeIntelligenceRequest
from .run import _notify_callback
from .timing import _non_negative_finite_metric, _pi_decision_timings
from .validation import IntelligenceResponseValidationError


async def _pi_request(
    pi_runtime, before_attempt, request, provider_config, candidate_events, priority_mode, on_usage,
):
    if not hasattr(pi_runtime, "evaluate"):
        raise TypeError("pi_runtime must expose an async evaluate method")
    await _notify_callback(before_attempt, 1)
    request_id = f"{_coach_run_id(request)}:pi:v1"
    payload = build_pi_coach_request(
        request,
        request_id=request_id,
        base_url=provider_config.get("base_url"),
        api_key=provider_config.get("api_key"),
        model=provider_config.get("model"),
        api_style=provider_config.get("api_style") or "chat_completions",
        timeout_seconds=float(provider_config.get("timeout_seconds") or 25.0),
        candidate_events=candidate_events,
        priority_mode=priority_mode,
    )
    try:
        result = await pi_runtime.evaluate(payload)
    except Exception as exc:
        # The new terminal contract can reject in the SDK after a paid turn.
        # Preserve only explicitly reported usage before propagating that
        # rejection; this is not a second call or a guessed charge.
        failure_metrics = getattr(exc, "metrics", None)
        if (request.request_metadata.get("current_need_contract") == "participation_need.v1"
                and isinstance(failure_metrics, Mapping) and isinstance(failure_metrics.get("usage"), Mapping)):
            await _notify_callback(on_usage, dict(failure_metrics["usage"]), 1)
        raise
    return result, request_id


def _verified_host_context(pi_runtime, request, result):
    sidecar = pi_runtime
    seen: set[int] = set()
    for _ in range(4):
        if isinstance(sidecar, PiCoachSidecar):
            break
        if sidecar is None or id(sidecar) in seen:
            sidecar = None
            break
        seen.add(id(sidecar))
        sidecar = getattr(sidecar, "_delegate", None)
    trusted_host = isinstance(sidecar, PiCoachSidecar)
    request = replace(request, document_evidence=tuple(result.get("host_source_evidence") or ()) if trusted_host else ())
    if trusted_host and result.get("host_project_state"):
        request = replace(request, knowledge_context={**request.knowledge_context, "project_state": result["host_project_state"]})
    if trusted_host and result.get("host_evidence"):
        registered = tuple(
            IntelligenceParagraph.from_payload(
                sidecar._host_evidence_paragraph(row), field="host_evidence",
            ) for row in result["host_evidence"]
        )
        original = {p.id: p for p in (*request.retrieval_paragraphs,
                                      *request.context_paragraphs, *request.new_paragraphs)}
        for paragraph in registered:
            previous = original.get(paragraph.id)
            if previous and (previous.text != paragraph.text or previous.revision != paragraph.revision):
                raise ValueError("host evidence conflicts with the request revision")
        request = replace(request, retrieval_paragraphs=request.retrieval_paragraphs + registered)
    return request, trusted_host


def _validate_current_need(result, request, metrics):
    from ..discussion_persistence import validate_participation_current_need

    try:
        current_need = validate_participation_current_need(result.get("current_need"),
            metadata=request.request_metadata, paragraphs_by_id=request.paragraphs_by_id,
            action=str(result.get("action") or ""))
    except ValueError as exc:
        failure = IntelligenceResponseValidationError(str(exc))
        failure.metrics = metrics
        raise failure from exc
    return current_need


def _pi_intervention(result, request, metrics):
    raw_intervention = result.get("intervention")
    try:
        raw_intervention, pending_assumptions = _mark_participation_unknown_assumptions(raw_intervention, request=request)
        if pending_assumptions:
            metrics["assumption_grounding"] = {"mode": "explicit_pending_check", "indices": pending_assumptions}
        raw_intervention, quantity_normalization = _normalize_pi_quantity_reference(raw_intervention, request=request)
        if quantity_normalization:
            metrics["quantity_reference_normalization"] = quantity_normalization
        raw_intervention, reason_grounding = _ground_pi_intervention_reason(raw_intervention, request=request)
        if reason_grounding:
            metrics["reason_grounding"] = reason_grounding
        intervention = parse_realtime_coach_response(
            json.dumps({"intervention": raw_intervention}, ensure_ascii=False),
            request=request,
        )
    except IntelligenceResponseValidationError as exc:
        grounded_intervention, grounded_fields = _ground_pi_deep_intervention(
            raw_intervention,
            request=request,
            validation_error=exc,
        )
        try:
            grounded_intervention, repaired_reason_grounding = _ground_pi_intervention_reason(grounded_intervention, request=request)
        except IntelligenceResponseValidationError as reason_exc:
            reason_exc.metrics = metrics
            raise
        if repaired_reason_grounding:
            metrics["reason_grounding"] = repaired_reason_grounding
            grounded_fields = (*grounded_fields, "reason")
        if not grounded_fields:
            # The bridge completed successfully, so retain its bounded diagnostics
            # when the host rejects the card. This keeps deep-answer failures bound
            # to their prompt profile and Answer without persisting model output.
            exc.metrics = metrics
            raise
        try:
            intervention = parse_realtime_coach_response(
                json.dumps({"intervention": grounded_intervention}, ensure_ascii=False),
                request=request,
            )
        except IntelligenceResponseValidationError as grounded_exc:
            grounded_exc.metrics = metrics
            raise
        metrics.update(
            {
                "host_grounding_applied": True,
                "host_grounding_fields": list(grounded_fields),
                "host_grounding_reason": str(exc)[:240],
            }
        )
    return intervention


def _filter_pi_intervention(priority_mode, intervention, metrics, result, request):
    # An asynchronous supplement is requested reading, not an interruption.
    # All evidence/hard-fact checks above still apply. Do not discard useful
    # conditional guidance using the unsolicited-interruption threshold.
    minimum_confidence = 0.60 if priority_mode == "deep" else 0.78
    if intervention is not None and intervention.confidence < minimum_confidence:
        metrics.update({"intervention_suppressed": True, "suppression_reason": "low_confidence"})
        intervention = None
    decision_reason = str(result.get("decision_reason") or "")[:160] or None
    if intervention is not None and metrics.get("reason_grounding"):
        decision_reason = intervention.reason[:160]
    allowed_evidence_ids = (
        request.writable_paragraph_ids
        if request.trigger_type not in {"user_request", "task_due", "answer_ready", "discussion_update"}
        else frozenset(request.paragraphs_by_id)
    )
    if intervention is not None and set(intervention.evidence_segment_ids).isdisjoint(allowed_evidence_ids):
        intervention = None
        metrics.update(
            {
                "intervention_suppressed": True,
                "suppression_reason": "stale_evidence",
            }
        )
        decision_reason = "Pi 建议未引用本轮新内容，已抑制重复提醒，保留上一条有依据建议。"
    return intervention, decision_reason


def _pi_result_timings(metrics):
    raw_decision_latency_ms = metrics.get("decision_latency_ms")
    if raw_decision_latency_ms is None:
        raw_decision_latency_ms = metrics.get("elapsed_ms")
    decision_latency_ms = _non_negative_finite_metric(raw_decision_latency_ms)
    # Only an explicitly observed streamed token may populate TTFT. Never use
    # the full decision duration as a substitute for a missing observation.
    ttft_ms = _non_negative_finite_metric(metrics.get("ttft_ms"))
    if (
        ttft_ms is not None
        and decision_latency_ms is not None
        and ttft_ms > decision_latency_ms
    ):
        ttft_ms = None
    timings = _pi_decision_timings(metrics)
    return decision_latency_ms, ttft_ms, timings

async def run_realtime_coach_via_pi(
    *,
    request: RealtimeIntelligenceRequest,
    pi_runtime: Any,
    provider_config: Mapping[str, Any],
    candidate_events: Sequence[Mapping[str, Any]] | None = None,
    before_attempt: Any = None,
    on_usage: Any = None,
    priority_mode: str = "realtime",
) -> dict[str, Any]:
    """Run the same evidence contract through the restricted Pi sidecar."""

    result, request_id = await _pi_request(
        pi_runtime, before_attempt, request, provider_config, candidate_events, priority_mode, on_usage,
    )
    # Tracing and the lane pool each wrap the host-owned Sidecar. Only accept
    # registry results after a bounded, cycle-safe chain reaches its real type.
    request, trusted_host = _verified_host_context(pi_runtime, request, result)
    metrics = dict(result.get("metrics")) if isinstance(result.get("metrics"), Mapping) else {}
    usage = metrics.get("usage") if isinstance(metrics.get("usage"), Mapping) else None
    await _notify_callback(on_usage, dict(usage) if usage is not None else None, 1)
    current_need = _validate_current_need(result, request, metrics)

    intervention = _pi_intervention(result, request, metrics)
    intervention, decision_reason = _filter_pi_intervention(priority_mode, intervention, metrics, result, request)
    decision_latency_ms, ttft_ms, timings = _pi_result_timings(metrics)
    return _with_coach_provenance(
        {
            "intervention": intervention,
            "transport_mode": "pi_agent_jsonl",
            "ttft_ms": ttft_ms,
            "decision_latency_ms": decision_latency_ms,
            "timings": timings,
            "usage": dict(usage) if usage is not None else None,
            "model": str(provider_config.get("model") or ""),
            "response_id": request_id,
            "finish_reason": str(result.get("action") or ""),
            "decision_reason": decision_reason,
            "agent_metrics": metrics,
            "host_evidence": result.get("host_evidence", []) if trusted_host else [],
            "source_evidence": list(request.document_evidence) if trusted_host else [],
            **({"current_need": current_need} if current_need is not None else {}),
        },
        request=request,
        origin="pi",
        provider_lane="pi_deep" if priority_mode == "deep" else "realtime",
        status="stale" if metrics.get("intervention_suppressed") else None,
        status_reason=("stale_evidence" if metrics.get("intervention_suppressed") else None),
    )
