from __future__ import annotations

import hashlib
from typing import Any, Mapping

from .constants import (
    INTELLIGENCE_DEBOUNCE_MS,
    INTELLIGENCE_DEEP_BUDGET_MS,
    INTELLIGENCE_MIN_EXECUTION_BUDGET_MS,
    INTELLIGENCE_REALTIME_BUDGET_MS,
    INTELLIGENCE_TIMING_SCHEMA_VERSION,
    REALTIME_COACH_EPISODE_CONTIGUOUS_GAP_MS,
)
from .errors import IntelligenceProjectionError


def _intelligence_event_context(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize the provenance contract for one applied intelligence event.

    Existing callers omit the context and retain the historical ``llm_first``
    event shape. The local reflex lane must opt in explicitly and cannot claim
    a Provider call or a remote runtime.
    """

    if value is None:
        return {"source": "llm_first"}
    if not isinstance(value, Mapping):
        raise IntelligenceProjectionError("intelligence event context must be an object")
    context = dict(value)
    source = str(context.get("source") or "").strip()
    if source != "local_reflex":
        raise IntelligenceProjectionError("intelligence event context source is unsupported")
    expected = {
        "source": "local_reflex",
        "llm_called": False,
        "llm_call_status": "not_called",
        "origin": "local_reflex",
        "runtime_used": "local_reflex",
        "pi_provider_attempted": False,
    }
    for field, expected_value in expected.items():
        if context.get(field) != expected_value:
            raise IntelligenceProjectionError(
                f"local_reflex event context requires {field}={expected_value!r}"
            )
    local_reflex_kind = str(context.get("local_reflex_kind") or "").strip()
    if local_reflex_kind not in _LOCAL_REFLEX_EVENT_TYPES:
        raise IntelligenceProjectionError("local_reflex event context kind is unsupported")
    evidence = context.get("evidence")
    if not isinstance(evidence, Mapping):
        raise IntelligenceProjectionError("local_reflex event context requires evidence")
    evidence_ids = evidence.get("segment_ids")
    if (
        not isinstance(evidence_ids, list)
        or not any(str(item).strip() for item in evidence_ids)
        or not str(evidence.get("quote") or "").strip()
    ):
        raise IntelligenceProjectionError(
            "local_reflex event context requires transcript evidence"
        )
    return context


def _require_local_reflex_provenance(
    value: Mapping[str, Any],
    *,
    field: str,
) -> None:
    expected = {
        "origin": "local_reflex",
        "runtime_used": "local_reflex",
        "pi_provider_attempted": False,
    }
    for key, expected_value in expected.items():
        if value.get(key) != expected_value:
            raise IntelligenceProjectionError(
                f"local_reflex {field} requires {key}={expected_value!r}"
            )


_LOCAL_REFLEX_EVENT_TYPES = {
    "missing_next_step": "execution_gap",
    "communication_clarity": "communication_clarity",
    "strong_objection": "discovery_gap",
    "pending_question": "question_to_user",
}


def _coach_decision_has_pi_provider_attempt(decision: Mapping[str, Any]) -> bool:
    """Return whether a durable coach decision consumed a Pi Provider call."""

    explicit = decision.get("pi_provider_attempted")
    if isinstance(explicit, bool):
        return explicit
    # Compatibility for decisions written before the explicit marker existed.
    # Circuit/deadline/detected-only paths used ``runtime_used = None``; a Pi
    # runtime result is therefore the narrowest durable legacy evidence.
    return (
        str(decision.get("runtime_requested") or "").strip().lower() == "pi"
        and str(decision.get("runtime_used") or "").strip().lower() == "pi"
    )


def _eligible_coach_candidate_events(decision: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw_candidates = decision.get("eligible_candidate_events")
    if not isinstance(raw_candidates, list):
        raw_candidates = decision.get("candidate_events")
    if not isinstance(raw_candidates, list):
        return []
    return [item for item in raw_candidates if isinstance(item, Mapping)]


def _timing_ms(value: Any) -> int | None:
    """Normalize one persisted wall-clock timestamp without inventing it."""

    if isinstance(value, bool) or value is None:
        return None
    try:
        normalized = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized if normalized >= 0 else None


def _normalized_coach_episode_speaker_key(value: Any) -> str:
    normalized = " ".join(str(value or "").split()).casefold()[:160]
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


def _normalized_coach_episode_descriptor(value: Any) -> dict[str, Any] | None:
    """Return a bounded, text-free episode descriptor or fail closed."""

    if not isinstance(value, Mapping):
        return None
    episode_id = str(value.get("episode_id") or "").strip()
    anchor_id = str(value.get("episode_anchor_id") or "").strip()
    source_track = str(value.get("episode_source_track") or "").strip()
    if (
        not episode_id
        or len(episode_id) > 256
        or not anchor_id
        or len(anchor_id) > 256
        or source_track not in {"microphone", "system_audio"}
    ):
        return None
    anchor_start_ms = _timing_ms(value.get("episode_anchor_start_ms"))
    anchor_end_ms = _timing_ms(value.get("episode_anchor_end_ms"))
    latest_start_ms = _timing_ms(value.get("episode_latest_start_ms"))
    latest_end_ms = _timing_ms(value.get("episode_latest_end_ms"))
    if (
        anchor_start_ms is None
        or anchor_end_ms is None
        or latest_start_ms is None
        or latest_end_ms is None
        or anchor_end_ms < anchor_start_ms
        or latest_end_ms < latest_start_ms
        or latest_end_ms < anchor_start_ms
    ):
        return None
    raw_speaker = value.get("episode_speaker")
    speaker = (
        str(raw_speaker).strip()[:160]
        if raw_speaker is not None and str(raw_speaker).strip()
        else None
    )
    speaker_key = _normalized_coach_episode_speaker_key(speaker)
    provided_speaker_key = str(value.get("episode_speaker_key") or "").strip().lower()
    if provided_speaker_key and provided_speaker_key != speaker_key:
        return None
    return {
        "episode_id": episode_id,
        "episode_anchor_id": anchor_id,
        "episode_source_track": source_track,
        "episode_speaker": speaker,
        "episode_speaker_key": speaker_key,
        "episode_anchor_start_ms": anchor_start_ms,
        "episode_anchor_end_ms": anchor_end_ms,
        "episode_latest_start_ms": latest_start_ms,
        "episode_latest_end_ms": latest_end_ms,
    }


def _coach_episode_descriptors_are_contiguous(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
) -> bool:
    """Match only the same source/speaker with overlapping or adjacent time."""

    normalized_left = _normalized_coach_episode_descriptor(left)
    normalized_right = _normalized_coach_episode_descriptor(right)
    if normalized_left is None or normalized_right is None:
        return False
    if (
        normalized_left["episode_source_track"]
        != normalized_right["episode_source_track"]
        or normalized_left["episode_speaker_key"]
        != normalized_right["episode_speaker_key"]
    ):
        return False
    # An empty speaker is not an identity. The current request can still group
    # paragraphs whose shared anchor is visible, but durable cross-window
    # inheritance must fail closed when diarization cannot establish a person.
    if not normalized_left["episode_speaker_key"]:
        return False
    left_start = int(normalized_left["episode_anchor_start_ms"])
    left_end = int(normalized_left["episode_latest_end_ms"])
    right_start = int(normalized_right["episode_anchor_start_ms"])
    right_end = int(normalized_right["episode_latest_end_ms"])
    if left_end < right_start:
        return right_start - left_end <= REALTIME_COACH_EPISODE_CONTIGUOUS_GAP_MS
    if right_end < left_start:
        return left_start - right_end <= REALTIME_COACH_EPISODE_CONTIGUOUS_GAP_MS
    return True


def _timing_validation_reasons(
    raw_values: Mapping[str, Any], values: Mapping[str, int | None],
) -> list[str]:
    reasons: list[str] = []
    for key, raw in raw_values.items():
        if raw is not None and values[key] is None:
            reasons.append(f"invalid_{key}")
        elif values[key] is None:
            reasons.append(f"missing_{key}")

    ordered_fields = (
        "job_created_at_ms",
        "final_committed_at_ms",
        "job_started_at_ms",
        "decision_completed_at_ms",
        "projected_at_ms",
    )
    for current_index, current in enumerate(ordered_fields):
        current_value = values[current]
        if current_value is None:
            continue
        for previous in ordered_fields[:current_index]:
            previous_value = values[previous]
            if previous_value is not None and current_value < previous_value:
                reasons.append(f"{current}_before_{previous}")
    return reasons


def _intelligence_timing_envelope(
    job: Mapping[str, Any],
    *,
    decision_completed_at_ms: Any = None,
    projected_at_ms: Any = None,
) -> dict[str, Any]:
    """Build the durable first-card timing chain and fail closed on bad data.

    The envelope is deliberately derived only from timestamps owned by the
    same job and evidence segment. Missing values, clock reversals, and
    superseded work remain visible in ``invalid_reasons`` but never enter a
    latency distribution.
    """

    raw_values = {
        "final_committed_at_ms": job.get("final_committed_at_ms"),
        "job_created_at_ms": job.get("job_created_at_ms", job.get("created_at_ms")),
        "job_started_at_ms": job.get("job_started_at_ms"),
        "decision_completed_at_ms": (
            decision_completed_at_ms
            if decision_completed_at_ms is not None
            else job.get("decision_completed_at_ms")
        ),
        "projected_at_ms": (
            projected_at_ms if projected_at_ms is not None else job.get("projected_at_ms")
        ),
    }
    values = {key: _timing_ms(value) for key, value in raw_values.items()}
    reasons = _timing_validation_reasons(raw_values, values)

    superseded = (
        str(job.get("status") or "") == "cancelled"
        and str(job.get("error_class") or "").strip().casefold() == "evidence_superseded"
    )
    if superseded:
        reasons.append("evidence_superseded")
    reasons = list(dict.fromkeys(reasons))
    valid = not reasons
    final_to_projection_ms = (
        values["projected_at_ms"] - values["final_committed_at_ms"]
        if valid
        and values["projected_at_ms"] is not None
        and values["final_committed_at_ms"] is not None
        else None
    )
    return {
        "schema_version": INTELLIGENCE_TIMING_SCHEMA_VERSION,
        "job_id": str(job.get("id") or "") or None,
        "evidence_segment_id": str(job.get("evidence_segment_id") or "") or None,
        **values,
        "valid": valid,
        "excluded": superseded,
        "invalid_reasons": reasons,
        "final_to_projection_ms": final_to_projection_ms,
        # Keep the replay/tool vocabulary as a compatibility alias while the
        # production contract uses the more explicit final_to_projection name.
        "e2e_latency_ms": final_to_projection_ms,
    }


def intelligence_deadline_at_ms(finalized_at_ms: int) -> int:
    """Return the one absolute realtime deadline for an intelligence turn.

    ``finalized_at_ms`` is the durable commit time of the ASR final.  A
    coalesced job intentionally retains this value rather than receiving a new
    budget for each additional final, so continuous speech cannot postpone a
    realtime decision indefinitely.
    """

    return max(0, int(finalized_at_ms)) + INTELLIGENCE_REALTIME_BUDGET_MS


def deep_intelligence_deadline_at_ms(requested_at_ms: int) -> int:
    """Return the bounded deadline for non-blocking Pi Answer enrichment."""

    return max(0, int(requested_at_ms)) + INTELLIGENCE_DEEP_BUDGET_MS


def intelligence_next_attempt_at_ms(
    *,
    now_ms: int,
    deadline_at_ms: int,
    debounce_ms: int = INTELLIGENCE_DEBOUNCE_MS,
) -> int:
    """Choose a debounce time without scheduling past a viable start.

    A late final may arrive after the viable-start boundary; in that case the
    job is claimable immediately.  The absolute deadline is never extended.
    """

    now_ms = max(0, int(now_ms))
    deadline_at_ms = max(0, int(deadline_at_ms))
    # Keep the public helper backwards compatible while allowing the live
    # ``llm_first`` application to shorten only its coalescing window. The
    # viable-start guard remains authoritative regardless of this hint.
    debounce_ms = max(0, int(debounce_ms))
    desired = now_ms + debounce_ms
    latest_viable_start = deadline_at_ms - INTELLIGENCE_MIN_EXECUTION_BUDGET_MS
    return max(now_ms, min(desired, latest_viable_start))
