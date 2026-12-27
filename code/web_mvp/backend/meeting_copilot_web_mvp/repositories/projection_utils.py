from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any, Mapping, Sequence

from .constants import _SEMANTIC_SENTENCE_END_RE, MAX_REVIEW_DOCUMENT_BYTES
from .errors import IntelligenceProjectionError
from .validation import _required


def transcript_revision_requires_refresh(original_text: str, corrected_text: str) -> bool:
    """Only whitespace and trailing full stops are safe automatic remaps.

    Any lexical change is conservatively material. Retain question marks,
    internal punctuation, decimal points and signs: they can change a fact.
    """

    def normalized(value: str) -> str:
        value = unicodedata.normalize("NFKC", value)
        value = re.sub(r"\s+", "", value)
        return value.rstrip("。.")

    return normalized(original_text) != normalized(corrected_text)


def _project_terminal_correction_status(segments: list[dict[str, Any]], *, meeting_state: str, active_correction: bool) -> None:
    """Keep snapshot and transcript pages consistent without rewriting history."""
    if meeting_state != "ended" or active_correction:
        return
    for segment in segments:
        if (
            segment["correction_status"] == "pending"
            and (segment.get("recovery_provenance") or {}).get("correction") == "not_requested"
        ):
            segment["correction_status"] = "not_requested"
            segment["correction_error_class"] = None
            segment["correction_status_provenance"] = "historical_recovery_not_requested"
            continue
        if segment["correction_status"] in {"pending", "processing"}:
            segment["correction_status"] = "failed_preserved_original"
            segment["correction_error_class"] = "correction_not_evaluated"
            segment["correction_status_provenance"] = "terminal_job_projection"


def _capture_freshness_summary(
    recordings: Sequence[Mapping[str, Any]],
    *,
    meeting_state: str,
    now_ms: int,
) -> dict[str, Any]:
    """Project recording leases into the public meeting-capture contract."""

    rows = [dict(recording) for recording in recordings]
    active_rows = [recording for recording in rows if str(recording.get("status") or "") == "active"]
    fresh_rows = [
        recording
        for recording in active_rows
        if int(recording.get("lease_until_ms") or 0) > now_ms
    ]
    if meeting_state != "live":
        state = "inactive"
    elif fresh_rows:
        state = "active"
    elif rows:
        state = "recoverable"
    else:
        state = "inactive"
    return {
        "state": state,
        "active_track_count": len(fresh_rows),
        "track_count": len({str(recording.get("track") or "") for recording in rows}),
        "last_heartbeat_at_ms": (
            max(int(recording.get("updated_at_ms") or 0) for recording in active_rows)
            if active_rows
            else None
        ),
        "lease_until_ms": (
            max(int(recording.get("lease_until_ms") or 0) for recording in active_rows)
            if active_rows
            else None
        ),
    }


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _compact_evidence(value: Any) -> str:
    return "".join(str(value or "").split())


def _entity_content_key(value: Any) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold().strip()
    normalized = "".join(normalized.split())
    return re.sub(r"[。！？!?；;，,、]+$", "", normalized)


def _merge_semantic_checkpoint_text(existing: str, incoming: str) -> str:
    left = str(existing or "").strip()
    right = str(incoming or "").strip()
    if not left:
        return right
    if not right:
        return left
    maximum_overlap = min(len(left), len(right), 80)
    for size in range(maximum_overlap, 1, -1):
        if left[-size:] == right[:size]:
            return f"{left}{right[size:]}"
    separator = " " if left[-1].isascii() and right[0].isascii() and left[-1].isalnum() and right[0].isalnum() else ""
    return f"{left}{separator}{right}"


def _semantic_sentence_count(text: str) -> int:
    return len(_SEMANTIC_SENTENCE_END_RE.findall(str(text or "")))


def _bounded_confidence(value: Any) -> float:
    if isinstance(value, bool):
        raise IntelligenceProjectionError("confidence must be between 0 and 1")
    try:
        normalized = float(value)
    except (TypeError, ValueError) as exc:
        raise IntelligenceProjectionError("confidence must be between 0 and 1") from exc
    if not 0 <= normalized <= 1:
        raise IntelligenceProjectionError("confidence must be between 0 and 1")
    return normalized


def _review_content_json(value: Any) -> str:
    try:
        serialized = _json_dump(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("document content must be JSON serializable") from exc
    if len(serialized.encode("utf-8")) > MAX_REVIEW_DOCUMENT_BYTES:
        raise ValueError(f"document content must not exceed {MAX_REVIEW_DOCUMENT_BYTES} bytes")
    return serialized


def _stable_id(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:24]
    return f"{prefix}_{digest}"


def transcript_evidence_hash(segment_id: str, normalized_text: str) -> str:
    """Return the canonical evidence identity for one transcript revision."""

    segment_id = _required(segment_id, "segment_id")
    normalized_text = _required(normalized_text, "normalized_text")
    return hashlib.sha256(f"{segment_id}\x1f{normalized_text}".encode("utf-8")).hexdigest()
