from __future__ import annotations

from typing import Any, Literal, Mapping

from meeting_copilot_web_mvp.coach_lifecycle import coach_decision_replaces_prior_intervention

from .coach_constants import COACH_HISTORY_LIMIT


def _normalized_history_text(*values: Any) -> str:
    return " ".join(" ".join(str(value or "").split()).casefold() for value in values if str(value or "").strip())


def _formal_projection_metadata(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    decision = payload.get("coach_decision") if isinstance(payload.get("coach_decision"), Mapping) else {}
    return {
        "source": payload.get("source"),
        "job_id": payload.get("job_id"),
        "batch_id": payload.get("batch_id"),
        "provider": payload.get("provider"),
        "model": payload.get("model"),
        # Explicit Pi silence is a valid formal outcome even when no Provider
        # request was admitted.  Fall back to the decision envelope so read
        # models retain the attempted/not-attempted distinction.
        "llm_called": payload.get("llm_called", decision.get("llm_called")),
        "formal_evidence": payload.get("evidence"),
    }


def _coach_follow_up_from_event_payload(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    intervention = payload.get("coach_intervention")
    decision = payload.get("coach_decision") if isinstance(payload.get("coach_decision"), Mapping) else {}
    if isinstance(intervention, Mapping):
        # ``say_this`` and ``why_now`` are the product card names.  Keep the
        # historical recommendation/reason aliases as a fallback so old
        # persisted events remain readable during migrations.
        recommendation = str(intervention.get("say_this") or intervention.get("recommendation") or "").strip()
        reason = str(intervention.get("why_now") or intervention.get("reason") or "").strip()
        if not recommendation or not reason:
            return None
        return {
            "question": recommendation,
            "say_this": recommendation,
            "reason": reason,
            "why_now": reason,
            "evidence_segment_ids": [
                str(item).strip() for item in intervention.get("evidence_segment_ids") or [] if str(item).strip()
            ],
            "evidence_quote": str(intervention.get("evidence_quote") or "").strip(),
            "source_evidence": list(intervention.get("source_evidence") or []),
            "trigger_type": intervention.get("trigger_type") or decision.get("trigger_type"),
            "urgency": str(intervention.get("urgency") or "medium"),
            "coach_event_type": str(intervention.get("event_type") or "").strip() or None,
            "title": str(intervention.get("title") or "").strip() or None,
            "confidence": intervention.get("confidence"),
            "coaching_package": (
                dict(intervention["coaching_package"])
                if isinstance(intervention.get("coaching_package"), Mapping)
                else None
            ),
            **_coach_follow_up_provenance(intervention, decision),
        }
    if decision:
        return None
    legacy_follow_up = payload.get("follow_up")
    if not isinstance(legacy_follow_up, Mapping) or not legacy_follow_up.get("coach_event_type"):
        return None
    question = str(legacy_follow_up.get("question") or "").strip()
    reason = str(legacy_follow_up.get("reason") or "").strip()
    return dict(legacy_follow_up) if question and reason else None


def _coach_follow_up_provenance(intervention, decision):
    return {
        key: value
        for key in (
            "provenance_version",
            "origin",
            "local_reflex_kind",
            "run_id",
            "decision_id",
            "evidence_revision",
            "status",
            "status_reason",
            "decision_reason",
            "created_at_ms",
            "first_token_at_ms",
            "completed_at_ms",
            "projected_at_ms",
            "dropped_at_ms",
            "ttft_ms",
            "decision_latency_ms",
            "deadline_at_ms",
            "soft_deadline_at_ms",
            "soft_cutoff_elapsed_ms",
            "soft_timeout_projection_at_ms",
            "delivery_status",
            "late_result_discarded",
            "valid_until_ms",
            "frozen_at_ms",
            "proposal_contract",
            "prompt_profile",
            "answer_id",
            "revision",
            "trigger_type",
            "user_request",
            "lifecycle_action",
            "supersedes_decision_id",
            "superseded_by",
            "coach_profile",
            "analysis_kind",
            "proposal_type",
            "topic_id",
            "analysis_basis_revision",
            "supporting_facts",
            "assumptions",
            "material_context",
            "work_item_id",
            "work_item_state",
            "work_item_version",
            "runtime_requested",
            "runtime_used",
            "pi_provider_attempted",
            "provider_reservation",
            "ui_render_receipt",
        )
        if (value := intervention.get(key, decision.get(key))) is not None
    }


def _coach_supersession_index(
    formal_events: list[dict[str, Any]],
) -> dict[str, tuple[str, Literal["retract", "deprioritize"]]]:
    """Project append-only decision links onto the intervention history."""

    supersessions: dict[str, tuple[str, Literal["retract", "deprioritize"]]] = {}
    for event in formal_events:
        if event.get("type") != "meeting.intelligence.applied":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        decision = payload.get("coach_decision")
        if not isinstance(decision, Mapping):
            continue
        if not coach_decision_replaces_prior_intervention(payload, decision):
            continue
        supersedes = str(decision.get("supersedes_decision_id") or "").strip()
        replacement = str(decision.get("decision_id") or "").strip()
        if not supersedes or not replacement or supersedes == replacement:
            continue
        action: Literal["retract", "deprioritize"] = (
            "retract" if decision.get("lifecycle_action") == "retract" else "deprioritize"
        )
        supersessions[supersedes] = (replacement, action)
    return supersessions


def _bounded_formal_coach_history(
    formal_events: list[dict[str, Any]],
    *,
    limit: int = COACH_HISTORY_LIMIT,
) -> list[dict[str, Any]]:
    history = _collect_formal_coach_history(formal_events)
    bounded = [
        {key: value for key, value in entry.items() if key != "_dedupe_key"} for entry in history[-max(0, limit) :]
    ]
    supersessions = _coach_supersession_index(formal_events)
    replacement_decisions: dict[str, Mapping[str, Any]] = {}
    for event in formal_events:
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        decision = payload.get("coach_decision")
        if isinstance(decision, Mapping):
            decision_id = str(decision.get("decision_id") or "").strip()
            if decision_id:
                replacement_decisions[decision_id] = decision
    projected: list[dict[str, Any]] = []
    for entry in bounded:
        decision_id = str(entry.get("decision_id") or "").strip()
        link = supersessions.get(decision_id)
        if link is None:
            projected.append(entry)
            continue
        replacement, action = link
        replacement_decision = replacement_decisions.get(replacement, {})
        lifecycle_status = (
            "resolved"
            if replacement_decision.get("status_reason") == "lifecycle_resolved"
            else "retracted"
            if action == "retract"
            else "superseded"
        )
        projected.append(
            {
                **entry,
                "superseded_by": replacement,
                "lifecycle_action": action,
                "lifecycle_status": lifecycle_status,
            }
        )
    return projected


def _collect_formal_coach_history(formal_events):
    history: list[dict[str, Any]] = []
    for event in formal_events:
        if event.get("type") != "meeting.intelligence.applied":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        follow_up = _coach_follow_up_from_event_payload(payload)
        if follow_up is None:
            continue
        question = str(follow_up.get("question") or "").strip()
        reason = str(follow_up.get("reason") or "").strip()
        if not question or not reason:
            continue
        entry = {
            **follow_up,
            **_formal_projection_metadata(event),
            "history_id": str(
                event.get("event_id") or f"coach:{event.get('seq') or event.get('aggregate_id') or len(history)}"
            ),
            "created_at_ms": int(event.get("occurred_at_ms") or 0),
        }
        entry.pop("ui_render_receipt", None)
        # A real coach decision is an immutable identity even when the model
        # repeats the same wording. Use its ID for lifecycle/supersession
        # history; only legacy payloads without an ID fall back to text.
        key = str(follow_up.get("decision_id") or "").strip() or _normalized_history_text(
            follow_up.get("coach_event_type"), question
        )
        if history and history[-1]["_dedupe_key"] == key:
            history[-1] = {**entry, "_dedupe_key": key}
        else:
            history.append({**entry, "_dedupe_key": key})
    return history
