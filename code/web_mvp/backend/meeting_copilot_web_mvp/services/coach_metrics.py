from __future__ import annotations

import math
from typing import Any, Mapping

from .coach_constants import (
    _PUBLIC_COACH_METRIC_BOOLEANS,
    _PUBLIC_COACH_METRIC_LISTS,
    _PUBLIC_COACH_METRIC_NUMBERS,
    _PUBLIC_COACH_METRIC_STRINGS,
)


def _public_coach_agent_metrics(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return safe, bounded Agent metrics for formal events and snapshots."""

    if not isinstance(value, Mapping):
        return {}
    result: dict[str, Any] = {}
    _copy_coach_metric_fields(value, result)
    timings = _copy_coach_grounding_metrics(value, result)
    if isinstance(timings, Mapping):
        timing_payload: dict[str, Any] = {}
        clock = timings.get("clock")
        if isinstance(clock, str) and clock in {"unix_epoch_ms", "monotonic_ms"}:
            timing_payload["clock"] = clock
        for key in ("started_at_ms", "first_token_at_ms", "completed_at_ms"):
            raw = timings.get(key)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)):
                timing_payload[key] = raw
        if timing_payload:
            result["timings"] = timing_payload
    usage = value.get("usage")
    if isinstance(usage, Mapping):
        usage_payload = {
            key: usage[key]
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
            if isinstance(usage.get(key), (int, float))
            and not isinstance(usage.get(key), bool)
            and math.isfinite(float(usage[key]))
        }
        if usage_payload:
            result["usage"] = usage_payload
    return result


def _copy_coach_metric_fields(value, result):
    for key in _PUBLIC_COACH_METRIC_NUMBERS:
        raw = value.get(key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) and math.isfinite(float(raw)):
            result[key] = raw
    for key in _PUBLIC_COACH_METRIC_BOOLEANS:
        raw = value.get(key)
        if isinstance(raw, bool):
            result[key] = raw
    for key in _PUBLIC_COACH_METRIC_STRINGS:
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            result[key] = raw.strip()[:128]
    for key in _PUBLIC_COACH_METRIC_LISTS:
        raw = value.get(key)
        if isinstance(raw, (list, tuple)):
            bounded: list[Any] = []
            for item in raw[:24]:
                if isinstance(item, str):
                    bounded.append(item[:128])
                elif isinstance(item, Mapping):
                    name = item.get("tool") or item.get("name")
                    code = item.get("code")
                    if isinstance(name, str) or isinstance(code, str):
                        bounded.append(
                            {
                                **({"tool": name[:128]} if isinstance(name, str) else {}),
                                **({"code": code[:128]} if isinstance(code, str) else {}),
                            }
                        )
            result[key] = bounded
    raw_claim_fields = value.get("response_validation_claim_fields")
    if isinstance(raw_claim_fields, Mapping):
        categories = {"number", "deadline", "owner", "state", "state_subject", "material_term", "product_name"}
        safe_claim_fields = {}
        for field in ("title", "recommendation", "reason", "assumptions"):
            raw_categories = raw_claim_fields.get(field)
            if isinstance(raw_categories, (list, tuple)):
                safe_claim_fields[field] = list(
                    dict.fromkeys(item for item in raw_categories[:12] if isinstance(item, str) and item in categories)
                )
        result["response_validation_claim_fields"] = safe_claim_fields


def _copy_coach_grounding_metrics(value, result):
    timings = value.get("timings")
    quantity_normalization = value.get("quantity_reference_normalization")
    if (
        isinstance(quantity_normalization, Mapping)
        and quantity_normalization.get("mode") == "remove_anaphoric_count"
        and type(quantity_normalization.get("removed_references")) is int
        and 1 <= quantity_normalization["removed_references"] <= 6
    ):
        result["quantity_reference_normalization"] = {
            "mode": "remove_anaphoric_count",
            "removed_references": quantity_normalization["removed_references"],
        }
    reason_grounding = value.get("reason_grounding")
    if (
        isinstance(reason_grounding, Mapping)
        and isinstance(reason_grounding.get("mode"), str)
        and reason_grounding["mode"] in {"filtered", "source_quote_fallback"}
    ):
        safe_reason_grounding: dict[str, Any] = {"mode": reason_grounding["mode"]}
        for key in ("removed_lines", "retained_lines"):
            raw = reason_grounding.get(key)
            if type(raw) is int and 0 <= raw <= 300:
                safe_reason_grounding[key] = raw
        if reason_grounding.get("source_type") is None or (
            isinstance(reason_grounding.get("source_type"), str)
            and reason_grounding["source_type"] in {"document", "transcript", "meeting_attachment"}
        ):
            safe_reason_grounding["source_type"] = reason_grounding.get("source_type")
        result["reason_grounding"] = safe_reason_grounding
    return timings
