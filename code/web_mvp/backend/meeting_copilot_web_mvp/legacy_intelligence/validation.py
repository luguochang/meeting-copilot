from __future__ import annotations

import json
from typing import Any, Mapping, Sequence


class IntelligenceResponseValidationError(ValueError):
    """A model response failed schema, version, or evidence validation."""

    retryable = False

    def __init__(self, message: str, *, category: str = "structural", claim_fields: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.claim_fields = dict(claim_fields or {})


def _decode_json_object(content: Any) -> Mapping[str, Any]:
    if not isinstance(content, str) or not content.strip():
        raise IntelligenceResponseValidationError("intelligence response must be non-empty JSON text")
    value = content.strip()
    if value.startswith("```"):
        lines = value.splitlines()
        if len(lines) < 3 or not lines[-1].strip().startswith("```"):
            raise IntelligenceResponseValidationError("malformed fenced JSON response")
        value = "\n".join(lines[1:-1]).strip()
    try:
        payload = json.loads(value)
    except json.JSONDecodeError as exc:
        raise IntelligenceResponseValidationError("intelligence response is not valid JSON") from exc
    if not isinstance(payload, Mapping):
        raise IntelligenceResponseValidationError("intelligence response must be a JSON object")
    return payload


def _required_array(value: Any, field: str) -> list[Any]:
    if not isinstance(value, list):
        raise IntelligenceResponseValidationError(f"{field} must be an array")
    return value


def _required_object(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise IntelligenceResponseValidationError(f"{field} must be an object")
    return value


def _required_text(value: Any, field: str, *, maximum: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    if len(normalized) > maximum:
        raise ValueError(f"{field} exceeds {maximum} characters")
    return normalized


def _required_response_text(value: Any, field: str, *, maximum: int) -> str:
    try:
        return _required_text(value, field, maximum=maximum)
    except ValueError as exc:
        raise IntelligenceResponseValidationError(str(exc)) from exc


def _response_alias_text(
    item: Mapping[str, Any],
    *,
    primary_key: str,
    alias_keys: tuple[str, ...],
    field: str,
    alias_field: str,
    maximum: int,
) -> str:
    """Read a card field using its legacy and product-facing names.

    Both names may be present during the migration, but accepting divergent
    values would make the rendered card disagree with the audited payload.
    Fail closed instead of choosing one silently.
    """

    primary = _optional_response_text(item.get(primary_key), field, maximum=maximum)
    alias_value = next((item[key] for key in alias_keys if key in item), None)
    alias = _optional_response_text(alias_value, alias_field, maximum=maximum)
    if primary is not None and alias is not None and primary != alias:
        raise IntelligenceResponseValidationError(
            f"{field} and {alias_field} must match",
            category="structural",
        )
    value = primary or alias
    if value is None:
        return _required_response_text(None, field, maximum=maximum)
    return value


def _optional_text(value: Any, *, maximum: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("optional text value must be text or null")
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > maximum:
        raise ValueError(f"optional text exceeds {maximum} characters")
    return normalized


def _optional_response_text(value: Any, field: str, *, maximum: int) -> str | None:
    try:
        return _optional_text(value, maximum=maximum)
    except ValueError as exc:
        raise IntelligenceResponseValidationError(f"{field}: {exc}") from exc


def _positive_integer(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a positive integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a positive integer") from exc
    if number <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return number


def _response_positive_integer(value: Any, field: str) -> int:
    try:
        return _positive_integer(value, field)
    except ValueError as exc:
        raise IntelligenceResponseValidationError(str(exc)) from exc


def _response_non_negative_integer(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise IntelligenceResponseValidationError(f"{field} must be a non-negative integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise IntelligenceResponseValidationError(f"{field} must be a non-negative integer") from exc
    if number < 0:
        raise IntelligenceResponseValidationError(f"{field} must be a non-negative integer")
    return number


def _optional_non_negative_integer(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a non-negative integer")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a non-negative integer") from exc
    if number < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return number


def _optional_confidence(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a number from 0 to 1")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a number from 0 to 1") from exc
    if not 0 <= number <= 1:
        raise ValueError(f"{field} must be a number from 0 to 1")
    return number


def _bounded_unique_text_items(
    value: Any,
    field: str,
    *,
    maximum_items: int,
    maximum_characters: int,
) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise ValueError(f"{field} must be an array")
    if len(value) > maximum_items:
        raise ValueError(f"{field} must contain at most {maximum_items} items")
    items: list[str] = []
    for index, raw_item in enumerate(value):
        item = _required_text(raw_item, f"{field}[{index}]", maximum=maximum_characters)
        if item not in items:
            items.append(item)
    return tuple(items)


def _role_hint_for_source_track(source_track: str) -> str:
    if source_track == "system_audio":
        return "remote_mix"
    if source_track == "microphone":
        return "self_or_room"
    return "unknown"


def _response_confidence(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise IntelligenceResponseValidationError(f"{field} must be a number from 0 to 1")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise IntelligenceResponseValidationError(f"{field} must be a number from 0 to 1") from exc
    if not 0 <= number <= 1:
        raise IntelligenceResponseValidationError(f"{field} must be a number from 0 to 1")
    return number


def _normalize_for_evidence(value: str) -> str:
    return "".join(str(value or "").split())


def _json_compatible(value: Any) -> Any:
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return json.loads(encoded)
    except (TypeError, ValueError) as exc:
        raise ValueError("rolling_state must contain only JSON-compatible values") from exc
