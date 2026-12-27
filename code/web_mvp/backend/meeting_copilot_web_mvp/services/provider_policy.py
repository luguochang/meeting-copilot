from __future__ import annotations

import time
from typing import Any, Mapping

from meeting_copilot_web_mvp import llm_service, provider_config_runtime
from meeting_copilot_web_mvp.realtime_provider_circuit import (
    CircuitAdmission,
    RealtimeProviderCircuit,
    normalize_retry_after_ms,
)

from .app_constants import (
    REALTIME_COACH_PROJECTION_RESERVE_MS,
    REALTIME_COACH_SOFT_CUTOFF_MS,
    REALTIME_COACH_SOFT_PROJECTION_RESERVE_MS,
    REALTIME_PROVIDER_CIRCUIT_SCOPES,
)


def _realtime_provider_identity(
    config: llm_service.LlmConfig | None,
    *,
    scope: str = "pi_realtime",
) -> tuple[str, ...]:
    """Return one lane-scoped effective realtime Provider identity.

    Callers often hold the general configuration (for example the status and
    health endpoints), while the coach normalizes to ``realtime_config``
    before admission. Normalize here as well so diagnostics, probes and jobs
    cannot observe different circuit rows for the same configured Provider.
    The scope suffix prevents one workload's latency profile from opening the
    circuit for another independent workload.
    """

    normalized_scope = str(scope or "").strip().lower()
    if normalized_scope not in REALTIME_PROVIDER_CIRCUIT_SCOPES:
        raise ValueError(f"unsupported realtime Provider circuit scope: {scope}")
    if config is None:
        return ("not_configured", f"scope:{normalized_scope}")
    config = llm_service.realtime_config(config)
    return (
        str(config.base_url),
        str(llm_service.provider_identifier(config)),
        str(config.model),
        str(config.realtime_model or config.model),
        str(config.api_style),
        str(llm_service.provider_idempotency_header_value(config.api_key) or ""),
        f"scope:{normalized_scope}",
    )


def _realtime_retry_after_ms(value: Any) -> int | None:
    """Extract a bounded provider backoff hint from direct or Pi outcomes."""

    candidates: list[Any] = []
    if isinstance(value, Mapping):
        for key in ("retry_after_ms", "provider_retry_after_ms", "retry_after"):
            if key in value:
                candidates.append(value.get(key))
        for metrics_key in ("agent_metrics", "metrics"):
            metrics = value.get(metrics_key)
            if isinstance(metrics, Mapping):
                for key in ("retry_after_ms", "provider_retry_after_ms", "retry_after"):
                    if key in metrics:
                        candidates.append(metrics.get(key))
    else:
        for key in ("retry_after_ms", "provider_retry_after_ms", "retry_after"):
            if hasattr(value, key):
                candidates.append(getattr(value, key))
    for candidate in candidates:
        normalized = normalize_retry_after_ms(candidate)
        if normalized is not None:
            return normalized
    return None


def _acquire_direct_semantic_provider_admission(
    circuit: RealtimeProviderCircuit,
    identity: Any,
) -> CircuitAdmission:
    """Allow one bounded recovery trial for this independent semantic scope.

    Pi outcomes belong to separate circuits, so they cannot recover this scope.
    The circuit enforces its cooldown and exclusive half-open lease; the normal
    semantic job deadline still bounds any admitted trial.  A retry therefore
    requires a new eligible job and cannot start an automatic outbound probe.
    """
    return circuit.acquire(identity)


def _elapsed_milliseconds(started_at_ns: int) -> int:
    elapsed_ns = max(0, time.monotonic_ns() - started_at_ns)
    return (elapsed_ns + 999_999) // 1_000_000


def _valid_host_coach_source_retraction(event: Mapping[str, Any]) -> bool:
    """Recognize the source writer's durable revocation without model claims."""
    payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
    decision = payload.get("coach_decision")
    if not isinstance(decision, Mapping):
        return False
    return bool(
        event.get("type") == "meeting.intelligence.applied"
        and (
            (
                event.get("causation_id") == "knowledge_context"
                and str(event.get("idempotency_key") or "").startswith("coach.knowledge_superseded:")
            )
            or (
                event.get("causation_id") == "discussion_context"
                and str(event.get("idempotency_key") or "").startswith("discussion.retract:")
            )
        )
        and decision.get("status") == "stale"
        and decision.get("lifecycle_action") == "retract"
        and decision.get("lifecycle_refresh") is True
        and str(decision.get("supersedes_decision_id") or "").strip()
        and str(decision.get("decision_id") or "").strip()
        and decision.get("decision_id") != decision.get("supersedes_decision_id")
        and payload.get("coach_intervention") is None
        and payload.get("follow_up") is None
    )


def _provider_probe_result_with_readiness(
    result: Mapping[str, Any],
    *,
    fallback_latency_ms: int,
) -> dict[str, Any]:
    """Attach the realtime contract only after latency and usage are valid."""

    if result.get("operational") is not True:
        raise ValueError("gateway probe did not report operational=true")
    if result.get("probe_kind") != "pi_tool_call" or result.get("tool_call_ready") is not True:
        raise ValueError("gateway probe did not prove Pi tool-call readiness")
    raw_latency_ms = result.get("probe_latency_ms")
    if raw_latency_ms is None:
        probe_latency_ms = fallback_latency_ms
    elif type(raw_latency_ms) is int and raw_latency_ms >= 0:
        probe_latency_ms = raw_latency_ms
    else:
        raise ValueError("gateway probe reported invalid latency")
    raw_usage = result.get("usage")
    if not isinstance(raw_usage, Mapping):
        raise ValueError("gateway probe reported invalid usage")
    usage: dict[str, int] = {}
    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = raw_usage.get(field)
        if type(value) is not int or value < 0:
            raise ValueError("gateway probe reported invalid usage")
        usage[field] = value
    if usage["total_tokens"] <= 0 or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]:
        raise ValueError("gateway probe reported inconsistent usage")
    return {
        **dict(result),
        "operational": True,
        "probe_kind": "pi_tool_call",
        "tool_call_ready": True,
        "realtime_ready": probe_latency_ms <= REALTIME_COACH_SOFT_CUTOFF_MS,
        "probe_latency_ms": probe_latency_ms,
        "realtime_cutoff_ms": REALTIME_COACH_SOFT_CUTOFF_MS,
        "usage": usage,
    }


def _mark_provider_probe_succeeded(
    config: llm_service.LlmConfig,
    result: Mapping[str, Any],
) -> None:
    provider_config_runtime.mark_probe_succeeded(
        config,
        latency_ms=result.get("probe_latency_ms"),
        usage=(result.get("usage") if isinstance(result.get("usage"), Mapping) else None),
        realtime_ready=(result.get("realtime_ready") if isinstance(result.get("realtime_ready"), bool) else None),
    )


def _realtime_coach_budget_ms(
    *,
    deadline_at_ms: int | None,
    now_ms: int,
    configured_timeout_seconds: float,
) -> tuple[int | None, int]:
    """Return job time remaining and the bounded Pi decision budget."""

    configured_timeout_ms = max(1, int(max(0.001, float(configured_timeout_seconds)) * 1_000))
    if deadline_at_ms is None:
        return None, configured_timeout_ms
    remaining_ms = max(0, int(deadline_at_ms) - int(now_ms))
    provider_budget_ms = max(0, remaining_ms - REALTIME_COACH_PROJECTION_RESERVE_MS)
    return remaining_ms, min(configured_timeout_ms, provider_budget_ms)


def _realtime_coach_soft_deadline_at_ms(
    *,
    final_committed_at_ms: Any,
    fallback_created_at_ms: Any = None,
) -> int | None:
    """Return the absolute product cutoff without extending the hard deadline."""

    def non_negative_int(value: Any) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            normalized = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return normalized if normalized >= 0 else None

    base_ms = non_negative_int(final_committed_at_ms)
    if base_ms is None:
        base_ms = non_negative_int(fallback_created_at_ms)
    if base_ms is None:
        return None
    return base_ms + REALTIME_COACH_SOFT_CUTOFF_MS


def _realtime_coach_soft_budget_ms(
    *,
    soft_deadline_at_ms: int | None,
    now_ms: int,
) -> tuple[int | None, int]:
    """Return remaining soft time and its provider budget after reserve."""

    if soft_deadline_at_ms is None:
        return None, 0
    remaining_ms = max(0, int(soft_deadline_at_ms) - int(now_ms))
    provider_budget_ms = max(0, remaining_ms - REALTIME_COACH_SOFT_PROJECTION_RESERVE_MS)
    return remaining_ms, provider_budget_ms
