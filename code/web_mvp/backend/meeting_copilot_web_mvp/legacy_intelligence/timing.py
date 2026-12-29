from __future__ import annotations

import math
from typing import Any, Mapping

from .provenance import _coach_run_id, _with_coach_provenance
from .request import RealtimeIntelligenceRequest
from .validation import IntelligenceResponseValidationError


def _non_negative_finite_metric(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    normalized = float(value)
    return normalized if math.isfinite(normalized) and normalized >= 0 else None


def _pi_decision_timings(metrics: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize the bridge's observed wall-clock chain without inventing stages."""

    raw = metrics.get("timings")
    timing_values = raw if isinstance(raw, Mapping) else {}
    clock = str(timing_values.get("clock") or "").strip()
    started_at_ms = _non_negative_finite_metric(timing_values.get("started_at_ms"))
    first_token_at_ms = _non_negative_finite_metric(timing_values.get("first_token_at_ms"))
    completed_at_ms = _non_negative_finite_metric(timing_values.get("completed_at_ms"))
    if clock != "unix_epoch_ms":
        started_at_ms = None
        completed_at_ms = None
        first_token_at_ms = None
    elif started_at_ms is None or completed_at_ms is None or completed_at_ms < started_at_ms:
        started_at_ms = None
        completed_at_ms = None
        first_token_at_ms = None
    elif first_token_at_ms is not None and not started_at_ms <= first_token_at_ms <= completed_at_ms:
        first_token_at_ms = None
    return {
        "clock": "unix_epoch_ms" if clock == "unix_epoch_ms" else None,
        "started_at_ms": started_at_ms,
        "first_token_at_ms": first_token_at_ms,
        "completed_at_ms": completed_at_ms,
    }


def _pi_fallback_reason(error: Exception) -> str:
    """Classify Pi failures without reflecting provider payloads or credentials."""

    message = str(error or "").strip().lower()
    code = str(getattr(error, "code", type(error).__name__))[:120]
    if any(token in message for token in ("temporarily unavailable", "service unavailable", "upstream")):
        return "provider_temporarily_unavailable"
    if "timed out" in message or "timeout" in message or code in {
        "agent_deadline_exceeded",
        "pi_timeout",
        "pi_startup_timeout",
    }:
        return "provider_timeout"
    if code in {"pi_unavailable", "pi_spawn_failed", "pi_transport_error"}:
        return "runtime_unavailable"
    if "protocol" in code or "protocol" in message:
        return "protocol_error"
    return code


def _can_fall_back_before_model_work(error: Exception) -> bool:
    """Avoid a second model call after Pi already consumed the realtime budget."""

    return str(getattr(error, "code", "")) in {
        "pi_unavailable",
        "pi_spawn_failed",
        "pi_startup_timeout",
        "pi_transport_error",
    }


def _silent_pi_failure(
    *,
    request: RealtimeIntelligenceRequest,
    provider_config: Mapping[str, Any],
    error: Exception,
    priority_mode: str = "realtime",
) -> dict[str, Any]:
    reason = _pi_fallback_reason(error)
    failure_metrics = (
        dict(getattr(error, "metrics"))
        if isinstance(getattr(error, "metrics", None), Mapping)
        else {}
    )
    # Keep validation failures diagnosable without archiving provider output.
    # The exception text contains only a bounded field/category reason; it does
    # not include the model response or meeting transcript.
    if isinstance(error, IntelligenceResponseValidationError):
        failure_metrics.update(
            {
                "response_validation_category": str(error.category or "structural")[:40],
                "response_validation_error": str(error)[:240],
                "response_validation_claim_fields": error.claim_fields,
            }
        )
    failure_metrics["fallback_suppressed"] = True
    return _with_coach_provenance(
        {
            "intervention": None,
            "transport_mode": "pi_agent_jsonl",
            "ttft_ms": None,
            "decision_latency_ms": None,
            "timings": _pi_decision_timings(failure_metrics),
            "usage": None,
            "model": str(provider_config.get("model") or ""),
            "response_id": f"{_coach_run_id(request)}:pi:v1",
            "finish_reason": "failed_open_silent",
            "decision_reason": "实时教练本轮超出响应预算，已保持静默。"
            if reason == "provider_timeout"
            else "实时教练本轮未能形成可靠建议，已保持静默。",
            "agent_metrics": failure_metrics,
            "runtime_requested": "pi",
            "runtime_used": "pi",
            "fallback_error_code": str(getattr(error, "code", type(error).__name__))[:120],
            "fallback_reason": reason,
        },
        request=request,
        origin="pi",
        status="timed_out" if reason == "provider_timeout" else "failed",
        status_reason=reason,
        provider_lane="pi_deep" if priority_mode == "deep" else "realtime",
    )
