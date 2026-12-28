from __future__ import annotations

import time
from typing import Any, Mapping

from meeting_copilot_web_mvp.coach_lifecycle import (
    coach_decision_replaces_prior_intervention,
    is_deep_answer_coach_decision,
)

from .coach_constants import COACH_HISTORY_LIMIT, RECENT_CONTEXT_HISTORY_LIMIT
from .coach_history import (
    _bounded_formal_coach_history,
    _coach_follow_up_from_event_payload,
    _formal_projection_metadata,
    _normalized_history_text,
)


def _bounded_coach_runtime_history(
    formal_events: list[dict[str, Any]],
    *,
    limit: int = COACH_HISTORY_LIMIT,
) -> list[dict[str, Any]]:
    """Keep terminal coach provenance for historical diagnostics.

    ``coach_history`` intentionally contains only renderable interventions so
    it cannot resurrect a stale card. Diagnostics need a separate, compact
    audit lane for timed-out/failed Pi runs and local-reflex fallbacks after a
    meeting has ended.
    """

    entries: list[dict[str, Any]] = []
    for event in formal_events:
        if event.get("type") != "meeting.intelligence.applied":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
        decision = payload.get("coach_decision")
        if not isinstance(decision, Mapping):
            continue
        status = str(decision.get("status") or "").strip()
        if status not in {"intervention", "not_triggered", "protected_silent", "timed_out", "failed", "stale"}:
            continue
        entry = {
            "decision_id": str(decision.get("decision_id") or "").strip() or None,
            "status": status,
            "status_reason": str(decision.get("status_reason") or "").strip() or None,
            "decision_reason": str(decision.get("decision_reason") or "").strip() or None,
            "origin": str(decision.get("origin") or payload.get("origin") or "").strip() or None,
            "runtime_requested": str(decision.get("runtime_requested") or "").strip() or None,
            "runtime_used": str(decision.get("runtime_used") or "").strip() or None,
            "pi_provider_attempted": decision.get("pi_provider_attempted"),
            "llm_called": decision.get("llm_called", payload.get("llm_called")),
            "llm_call_status": decision.get("llm_call_status", payload.get("llm_call_status")),
            "fallback_error_code": str(decision.get("fallback_error_code") or "").strip() or None,
            "fallback_reason": str(decision.get("fallback_reason") or "").strip() or None,
            "delivery_status": str(decision.get("delivery_status") or "").strip() or None,
            "late_result_discarded": decision.get("late_result_discarded"),
            "job_id": str(decision.get("job_id") or payload.get("job_id") or "").strip() or None,
            "run_id": str(decision.get("run_id") or "").strip() or None,
            "created_at_ms": decision.get("created_at_ms") or event.get("occurred_at_ms") or 0,
            "completed_at_ms": decision.get("completed_at_ms"),
            "provider": str(payload.get("provider") or "").strip() or None,
            "model": str(payload.get("model") or "").strip() or None,
        }
        if status in {"timed_out", "failed", "stale"}:
            entry["outcome"] = "failure"
        elif entry["origin"] == "local_reflex" or entry["runtime_used"] == "local_reflex":
            entry["outcome"] = "local_reflex_fallback"
        elif status == "intervention":
            entry["outcome"] = "intervention"
        else:
            entry["outcome"] = "silent"
        entries.append(entry)
    return entries[-max(0, limit) :]


def _coach_due_work_items(
    formal_events: list[dict[str, Any]],
    *,
    now_ms: int,
    limit: int = 24,
    durable_items: list[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Rebuild bounded task_due candidates from durable coach events.

    This is deliberately a read-only gate: an expired card becomes eligible
    for a host refresh without fabricating a new transcript paragraph or
    forcing a Provider call. A scheduler can inspect this list and decide
    whether new evidence exists before enqueueing work.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int):
        raise TypeError("now_ms must be an integer")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    if durable_items is not None:
        durable_due = _due_durable_commitments(durable_items, now_ms, limit)
        if durable_due:
            return list(reversed(durable_due))

    due: list[dict[str, Any]] = []
    for item in reversed(_bounded_formal_coach_history(formal_events, limit=limit)):
        if item.get("lifecycle_status") is not None:
            continue
        if item.get("lifecycle_action") != "retain":
            continue
        valid_until = item.get("valid_until_ms")
        if (
            str(item.get("prompt_profile") or "") in {"deep_answer", "participation"}
            or item.get("coach_profile") == "participation"
            or item.get("analysis_kind") == "participation"
        ):
            continue
        if not isinstance(valid_until, int) or valid_until > now_ms:
            continue
        decision_id = str(item.get("decision_id") or "").strip()
        if not decision_id:
            continue
        due.append(
            {
                "item_id": decision_id,
                "status": "due",
                "next_check_at_ms": valid_until,
                "coach_event_type": item.get("coach_event_type"),
                "title": item.get("title"),
                "evidence_segment_ids": list(item.get("evidence_segment_ids") or []),
                "evidence_quote": str(item.get("evidence_quote") or ""),
                "created_at_ms": int(item.get("created_at_ms") or 0),
            }
        )
        if len(due) >= limit:
            break
    return list(reversed(due))


def _due_durable_commitments(durable_items, now_ms, limit):
    durable_due: list[dict[str, Any]] = []
    for item in durable_items:
        if (
            not isinstance(item, Mapping)
            or str(item.get("state") or "") != "ready"
            or str(item.get("kind") or "") != "commitment"
        ):
            continue
        valid_until = item.get("next_check_at_ms")
        if not isinstance(valid_until, int) or valid_until > now_ms:
            continue
        decision_id = str(item.get("latest_decision_id") or "").strip()
        if not decision_id:
            continue
        evidence_links = item.get("evidence_links")
        evidence_ids = list(item.get("evidence_segment_ids") or [])
        quote = ""
        if isinstance(evidence_links, list) and evidence_links:
            quote = str(evidence_links[-1].get("quote") or "")
        durable_due.append(
            {
                "item_id": decision_id,
                "work_item_id": item.get("work_item_id"),
                "status": "due",
                "next_check_at_ms": valid_until,
                "coach_event_type": item.get("kind"),
                "title": item.get("title"),
                "evidence_segment_ids": evidence_ids,
                "evidence_quote": quote,
                "created_at_ms": int(item.get("created_at_ms") or 0),
            }
        )
        if len(durable_due) >= limit:
            break
    return durable_due


def _latest_formal_coach_follow_up(
    formal_events: list[dict[str, Any]],
    *,
    now_ms: int | None = None,
    current_answer_id: str | None = None,
) -> dict[str, Any] | None:
    effective_now_ms = time.time_ns() // 1_000_000 if now_ms is None else max(0, int(now_ms))
    for event in reversed(formal_events):
        if event.get("type") != "meeting.intelligence.applied":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        decision = payload.get("coach_decision")
        if isinstance(decision, Mapping) and not coach_decision_replaces_prior_intervention(
            payload,
            decision,
        ):
            continue
        follow_up = _coach_follow_up_from_event_payload(payload)
        if follow_up is None:
            if isinstance(decision, Mapping):
                return None
            continue
        if (
            current_answer_id
            and str(follow_up.get("answer_id") or "").strip()
            and str(follow_up.get("answer_id") or "").strip() != current_answer_id
        ):
            return None
        valid_until_ms = follow_up.get("valid_until_ms")
        if (
            valid_until_ms is not None
            and effective_now_ms >= int(valid_until_ms)
            and not (isinstance(decision, Mapping) and is_deep_answer_coach_decision(decision))
        ):
            return None
        question = str(follow_up.get("question") or "").strip()
        reason = str(follow_up.get("reason") or "").strip()
        if question and reason:
            return {**follow_up, **_formal_projection_metadata(event)}
        return None
    return None


def _latest_formal_coach_decision(formal_events: list[dict[str, Any]]) -> dict[str, Any] | None:
    latest_non_replacing: dict[str, Any] | None = None
    for event in reversed(formal_events):
        if event.get("type") != "meeting.intelligence.applied":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        decision = payload.get("coach_decision")
        if isinstance(decision, Mapping):
            projected = {**dict(decision), **_formal_projection_metadata(event)}
            if latest_non_replacing is None:
                latest_non_replacing = projected
            if coach_decision_replaces_prior_intervention(payload, decision):
                return projected
            continue
        follow_up = _coach_follow_up_from_event_payload(payload)
        if follow_up is not None:
            return {
                "status": "intervention",
                "origin": "direct_intelligence",
                "decision_reason": None,
                **_formal_projection_metadata(event),
            }
    return latest_non_replacing


def _latest_formal_semantic_follow_up(formal_events: list[dict[str, Any]]) -> dict[str, Any] | None:
    for event in reversed(formal_events):
        if event.get("type") != "meeting.intelligence.applied":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        follow_up = payload.get("semantic_follow_up")
        if not isinstance(follow_up, Mapping):
            return None
        question = str(follow_up.get("question") or "").strip()
        reason = str(follow_up.get("reason") or "").strip()
        return {**dict(follow_up), **_formal_projection_metadata(event)} if question and reason else None
    return None


def _bounded_recent_context_history(
    formal_events: list[dict[str, Any]],
    *,
    limit: int = RECENT_CONTEXT_HISTORY_LIMIT,
) -> list[dict[str, Any]]:
    event_kinds = {
        "meeting.topic.updated": ("topic", "topic"),
        "meeting.decision.updated": ("decision", "decision"),
        "meeting.open_question.updated": ("question", "question"),
    }
    history_by_key: dict[str, dict[str, Any]] = {}
    ordered_keys: list[str] = []
    for event in formal_events:
        event_type = str(event.get("type") or "")
        kind_and_key = event_kinds.get(event_type)
        if kind_and_key is None:
            continue
        kind, projection_key = kind_and_key
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        projection = payload.get(projection_key)
        if not isinstance(projection, dict):
            projection = payload.get("entity")
        if not isinstance(projection, dict):
            continue
        title = str(projection.get("text") or projection.get("title") or projection.get("question") or "").strip()
        if not title:
            continue
        summary = ""
        if kind == "topic":
            evidence = projection.get("evidence") if isinstance(projection.get("evidence"), dict) else {}
            summary = str(payload.get("summary") or evidence.get("summary") or "").strip()
        formal_evidence = payload.get("evidence") if isinstance(payload.get("evidence"), dict) else {}
        evidence_ids = formal_evidence.get("segment_ids") or projection.get("evidence_segment_ids") or []
        normalized_evidence_ids = (
            [str(item).strip() for item in evidence_ids if str(item).strip()] if isinstance(evidence_ids, list) else []
        )
        dedupe_key = _normalized_history_text(kind, title, summary)
        entry = {
            "context_id": str(
                event.get("event_id") or f"context:{event.get('seq') or event.get('aggregate_id') or len(ordered_keys)}"
            ),
            "kind": kind,
            "title": title,
            "summary": summary or None,
            "updated_at_ms": int(projection.get("updated_at_ms") or event.get("occurred_at_ms") or 0),
            "evidence_segment_ids": normalized_evidence_ids,
            **_formal_projection_metadata(event),
        }
        if dedupe_key not in history_by_key:
            ordered_keys.append(dedupe_key)
        history_by_key[dedupe_key] = entry
    return [history_by_key[key] for key in ordered_keys[-max(0, limit) :]]
