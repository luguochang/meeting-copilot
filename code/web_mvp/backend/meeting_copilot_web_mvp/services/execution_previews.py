from __future__ import annotations

import os
from typing import Any

from meeting_copilot_web_mvp.demo_evaluation import evaluate_demo_snapshot

from .app_constants import (
    LLM_EXECUTION_CANDIDATE_SELECTION_POLICY_VERSION,
    LLM_EXECUTION_DEFAULT_MAX_CANDIDATES_PER_RUN,
    LLM_EXECUTION_GAP_RULE_PRIORITY,
    LLM_EXECUTION_HARD_MAX_CANDIDATES_PER_RUN,
)


def _replay_evaluation(
    snapshot: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    expected_gap_rule_count = int(
        (metadata or {}).get(
            "expected_gap_rule_count",
            2 if snapshot.get("quality", {}).get("is_engineering_meeting", False) else 0,
        )
    )
    return evaluate_demo_snapshot(
        snapshot,
        expected_gap_rule_count=expected_gap_rule_count,
        source="replay_snapshot",
    )


def _live_evaluation(
    snapshot: dict[str, Any],
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    expected_gap_rule_count = int(
        (metadata or {}).get(
            "expected_gap_rule_count",
            2 if snapshot.get("quality", {}).get("is_engineering_meeting", False) else 0,
        )
    )
    return evaluate_demo_snapshot(
        snapshot,
        expected_gap_rule_count=expected_gap_rule_count,
        source="live_mock_stream",
    )


def _candidate_events_from_record(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "sequence": int(event.get("sequence", 0)),
            "event_id": str(event.get("id", "")),
            "event_type": str(event.get("event_type", "")),
            "at_ms": int(event.get("at_ms", 0)),
            "payload": dict(event.get("payload") or {}),
        }
        for event in record.get("events") or []
        if event.get("event_type") == "suggestion_candidate_event"
    ]


def _request_draft_events_from_record(record: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "sequence": int(event.get("sequence", 0)),
            "event_id": str(event.get("id", "")),
            "event_type": str(event.get("event_type", "")),
            "at_ms": int(event.get("at_ms", 0)),
            "payload": dict(event.get("payload") or {}),
        }
        for event in record.get("events") or []
        if event.get("event_type") == "llm_request_draft_event"
    ]


def _execution_previews_from_record(record: dict[str, Any]) -> list[dict[str, Any]]:
    session_id = str(record.get("session_id", ""))
    previews: list[dict[str, Any]] = []
    evidence_by_id = _evidence_spans_by_id_from_record(record)
    for event in record.get("events") or []:
        if event.get("event_type") != "llm_request_draft_event":
            continue
        payload = dict(event.get("payload") or {})
        request_id = str(payload.get("request_id", ""))
        evidence_span_ids = list(payload.get("evidence_span_ids") or [])
        evidence_spans = [
            evidence_by_id[evidence_id] for evidence_id in evidence_span_ids if evidence_id in evidence_by_id
        ]
        previews.append(
            {
                "execution_id": f"asr_llm_execution_preview_{request_id}",
                "execution_status": "preview_only",
                "request_id": request_id,
                "request_draft_event_id": str(event.get("id", "")),
                "request_draft_sequence": int(event.get("sequence", 0)),
                "request_type": str(payload.get("request_type", "")),
                "target_candidate_id": str(payload.get("target_candidate_id", "")),
                "target_type": str(payload.get("target_type", "")),
                "target_id": str(payload.get("target_id", "")),
                "gap_rule_id": str(payload.get("gap_rule_id", "")),
                "prompt_version": "suggestion-card-execution-preview.v1",
                "provider": "not_configured",
                "model": "not_called",
                "llm_call_status": "not_called",
                "schema_name": "SuggestionCardV1",
                "schema_status": "not_generated",
                "card_status": "not_created",
                "cost_status": "not_estimated",
                "idempotency_key": (f"live_asr_execution_preview:{session_id}:{request_id}"),
                "source_event_ids": list(payload.get("source_event_ids") or []),
                "evidence_span_ids": evidence_span_ids,
                "evidence_spans": evidence_spans,
                "evidence_context": _render_evidence_context(evidence_spans),
                "segment_batch": list(payload.get("segment_batch") or []),
                "candidate_confidence": payload.get("candidate_confidence"),
                "candidate_confidence_level": payload.get("candidate_confidence_level"),
                "candidate_degradation_reasons": list(payload.get("candidate_degradation_reasons") or []),
                "input_summary": str(payload.get("input_summary", "")),
                "suggested_prompt": str(payload.get("suggested_prompt", "")),
            }
        )
    return previews


def _enabled_execution_candidate_limit(
    requested_max_candidates: int | None = None,
) -> tuple[int, str]:
    if requested_max_candidates is not None:
        return (
            min(
                max(int(requested_max_candidates), 1),
                LLM_EXECUTION_HARD_MAX_CANDIDATES_PER_RUN,
            ),
            "request_max_candidates",
        )
    raw_value = os.environ.get("LLM_EXECUTION_MAX_CANDIDATES_PER_RUN")
    try:
        value = int(raw_value) if raw_value else LLM_EXECUTION_DEFAULT_MAX_CANDIDATES_PER_RUN
    except (TypeError, ValueError):
        value = LLM_EXECUTION_DEFAULT_MAX_CANDIDATES_PER_RUN
    reason = "env_max_candidates" if raw_value else "default_max_candidates"
    return min(max(value, 1), LLM_EXECUTION_HARD_MAX_CANDIDATES_PER_RUN), reason


def _execution_preview_candidate_id(preview: dict[str, Any]) -> str:
    return str(preview.get("target_candidate_id") or preview.get("request_id") or preview.get("execution_id") or "")


def _execution_preview_confidence(preview: dict[str, Any]) -> float:
    try:
        return float(preview.get("candidate_confidence"))
    except (TypeError, ValueError):
        return 0.0


def _execution_preview_rank(
    indexed_preview: tuple[int, dict[str, Any]],
) -> tuple[float, int, int, int]:
    index, preview = indexed_preview
    gap_rule_id = str(preview.get("gap_rule_id") or "")
    try:
        sequence = int(preview.get("request_draft_sequence") or 0)
    except (TypeError, ValueError):
        sequence = 0
    return (
        -_execution_preview_confidence(preview),
        LLM_EXECUTION_GAP_RULE_PRIORITY.get(gap_rule_id, 99),
        sequence,
        index,
    )


def _select_enabled_execution_previews(
    previews: list[dict[str, Any]],
    *,
    max_candidates: int,
    requested_max_candidates: int | None = None,
    selection_reason: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    ranked = sorted(enumerate(previews), key=_execution_preview_rank)
    selected_indexes: list[int] = []
    selected_set: set[int] = set()
    seen_gap_rules: set[str] = set()

    for index, preview in ranked:
        if len(selected_indexes) >= max_candidates:
            break
        gap_rule_id = str(preview.get("gap_rule_id") or "")
        if gap_rule_id in seen_gap_rules:
            continue
        selected_indexes.append(index)
        selected_set.add(index)
        seen_gap_rules.add(gap_rule_id)

    for index, _preview in ranked:
        if len(selected_indexes) >= max_candidates:
            break
        if index in selected_set:
            continue
        selected_indexes.append(index)
        selected_set.add(index)

    selected = [previews[index] for index in selected_indexes]
    skipped = [preview for index, preview in enumerate(previews) if index not in selected_set]
    selection = {
        "policy_version": LLM_EXECUTION_CANDIDATE_SELECTION_POLICY_VERSION,
        "max_candidates": max_candidates,
        "requested_max_candidates": requested_max_candidates,
        "selection_reason": selection_reason,
        "total_candidates": len(previews),
        "selected_count": len(selected),
        "skipped_count": len(skipped),
        "selection_applied": len(skipped) > 0,
        "selected_candidate_ids": [_execution_preview_candidate_id(preview) for preview in selected],
        "skipped_candidate_ids": [_execution_preview_candidate_id(preview) for preview in skipped],
    }
    return selected, selection


def _evidence_spans_by_id_from_record(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    evidence_by_id: dict[str, dict[str, Any]] = {}
    for event in record.get("events") or []:
        payload = dict(event.get("payload") or {})
        event_type = str(event.get("event_type") or "")
        normalized_event_text = str(payload.get("normalized_text") or "").strip()
        event_segment_id = str(payload.get("segment_id") or "")
        for raw_span in payload.get("evidence_spans") or []:
            if not isinstance(raw_span, dict):
                continue
            evidence_id = str(raw_span.get("id") or "")
            if not evidence_id:
                continue
            span_segment_id = str(raw_span.get("segment_id") or "")
            quote = str(raw_span.get("quote") or "")
            if (
                event_type in {"final", "transcript_final", "transcript_revision"}
                and normalized_event_text
                and span_segment_id == event_segment_id
            ):
                quote = normalized_event_text
            evidence_by_id[evidence_id] = {
                "id": evidence_id,
                "segment_id": span_segment_id,
                "start_ms": int(raw_span.get("start_ms") or 0),
                "end_ms": int(raw_span.get("end_ms") or 0),
                "quote": quote,
                "status": str(raw_span.get("status") or "active"),
            }
    return evidence_by_id


def _render_evidence_context(evidence_spans: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for span in evidence_spans:
        quote = str(span.get("quote") or "").strip()
        if not quote:
            continue
        parts.append(
            f"[{_format_mmss(int(span.get('start_ms') or 0))}-{_format_mmss(int(span.get('end_ms') or 0))}] {quote}"
        )
    return "\n".join(parts)


def _format_mmss(ms: int) -> str:
    total_seconds = max(0, ms) // 1000
    minutes = total_seconds // 60
    seconds = total_seconds % 60
    return f"{minutes:02d}:{seconds:02d}"


def _disabled_execution_runs_from_record(record: dict[str, Any]) -> list[dict[str, Any]]:
    session_id = str(record.get("session_id", ""))
    runs: list[dict[str, Any]] = []
    for preview in _execution_previews_from_record(record):
        request_id = str(preview["request_id"])
        execution_id = str(preview["execution_id"])
        run = {
            **preview,
            "run_id": f"asr_llm_execution_run_disabled_{execution_id}",
            "run_status": "skipped",
            "skip_reason": "llm_executor_disabled",
            "idempotency_key": (f"live_asr_execution_run:disabled:{session_id}:{request_id}"),
        }
        runs.append(run)
    return runs
