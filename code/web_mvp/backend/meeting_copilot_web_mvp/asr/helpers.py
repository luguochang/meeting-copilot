"""Streaming text, confidence and projection rules independent of session state."""

from __future__ import annotations

import math
import traceback
from pathlib import Path
from typing import Any, Mapping

from meeting_copilot_web_mvp.asr_refiner import (
    BACKGROUND_REFINEMENT_WARMING_REASON,
    ONLINE_FINAL_RESOURCE_GUARD_ERRORS,
    ONLINE_ONLY_REFINEMENT_REASON,
    WARMING_REFINEMENT_REASON,
    realtime_refiner_policy,
)
from meeting_copilot_web_mvp.transcript_normalizer import normalize as _normalize_text

from .constants import (
    ASR_CONFIDENCE_SOURCE_OFFLINE_UNAVAILABLE,
    ASR_CONFIDENCE_SOURCE_REALTIME_INVALID,
    ASR_CONFIDENCE_SOURCE_REALTIME_REPORTED,
    ASR_CONFIDENCE_SOURCE_REALTIME_UNAVAILABLE,
    INCREMENTAL_ENDPOINT_TEXT_MAX_CHARS,
    LIVE_PROJECTION_MAX_FINALS,
    LIVE_PROJECTION_MAX_PARTIALS,
    STABLE_PARTIAL_CANDIDATE_MARKERS,
    STABLE_PARTIAL_CANDIDATE_MIN_CHARS,
    STABLE_PARTIAL_CANDIDATE_MIN_CONFIDENCE,
)
from .protocols import StreamRecognizer


def _is_meaningful_authoritative_final(text: str) -> bool:
    """Reject single-character endpoint hallucinations without dropping short replies."""

    return sum(character.isalnum() for character in str(text or "")) >= 2


def _asr_confidence_metadata(
    event: Mapping[str, Any],
    *,
    offline_refinement: bool = False,
) -> dict[str, Any]:
    """Preserve real ASR scores and keep unavailable scores explicit."""

    if offline_refinement:
        return {
            "confidence": None,
            "confidence_source": ASR_CONFIDENCE_SOURCE_OFFLINE_UNAVAILABLE,
        }
    confidence = event.get("confidence")
    if isinstance(confidence, bool):
        return {
            "confidence": None,
            "confidence_source": ASR_CONFIDENCE_SOURCE_REALTIME_INVALID,
        }
    if confidence is not None:
        try:
            numeric_confidence = float(confidence)
        except (TypeError, ValueError):
            return {
                "confidence": None,
                "confidence_source": ASR_CONFIDENCE_SOURCE_REALTIME_INVALID,
            }
        if not math.isfinite(numeric_confidence) or not 0.0 <= numeric_confidence <= 1.0:
            return {
                "confidence": None,
                "confidence_source": ASR_CONFIDENCE_SOURCE_REALTIME_INVALID,
            }
    confidence_source = str(event.get("confidence_source") or "").strip()
    if not confidence_source:
        confidence_source = (
            ASR_CONFIDENCE_SOURCE_REALTIME_REPORTED
            if confidence is not None
            else ASR_CONFIDENCE_SOURCE_REALTIME_UNAVAILABLE
        )
    return {
        "confidence": confidence,
        "confidence_source": confidence_source,
    }


def _merge_incremental_chunk_text(
    previous: str,
    current: str,
    *,
    max_chars: int = INCREMENTAL_ENDPOINT_TEXT_MAX_CHARS,
) -> str:
    """Join explicitly incremental ASR chunks without touching snapshots.

    FunASR's online Paraformer returns newly decoded audio windows rather than
    a cumulative hypothesis.  Chunks can overlap by a few characters, while
    English words often arrive split at a boundary.  The function therefore
    removes the longest suffix/prefix overlap and inserts a separator only at
    two ASCII-word boundaries.  A hard character limit keeps malformed or
    adversarial providers from growing the endpoint state without bound.
    """

    previous_text = str(previous or "").strip()
    current_text = str(current or "").strip()
    if not current_text:
        return previous_text[-max_chars:]
    if not previous_text:
        return current_text[-max_chars:]
    if current_text == previous_text:
        return previous_text[-max_chars:]
    if current_text.startswith(previous_text):
        merged = current_text
    else:
        overlap = 0
        for size in range(min(len(previous_text), len(current_text)), 0, -1):
            if previous_text[-size:] == current_text[:size]:
                overlap = size
                break
        suffix = current_text[overlap:]
        needs_space = (
            bool(suffix)
            and previous_text[-1].isascii()
            and previous_text[-1].isalnum()
            and suffix[0].isascii()
            and suffix[0].isalnum()
        )
        merged = previous_text + (" " if needs_space else "") + suffix
    return merged[-max_chars:]


def _uses_online_final_resource_policy(refinement: Any, fallback_text: str) -> bool:
    return (
        str(getattr(refinement, "status", "")) == "bypassed"
        and str(getattr(refinement, "reason", "")) == ONLINE_ONLY_REFINEMENT_REASON
        and _is_meaningful_authoritative_final(fallback_text)
    )


def _uses_online_final_resource_guard(
    refinement: Any,
    fallback_text: str,
    *,
    boundary_acknowledged: bool,
    has_speech_audio: bool,
) -> bool:
    """Keep a closed online utterance when optional refinement lacks capacity.

    This never authorizes a partial by itself, retries a heavy worker, or
    treats a transport/model/probe failure as a resource refusal.
    """
    return (
        realtime_refiner_policy()["mode"] in {"on_demand", "prewarm"}
        and str(getattr(refinement, "status", "")) == "failed"
        and str(getattr(refinement, "reason", "")) in ONLINE_FINAL_RESOURCE_GUARD_ERRORS
        and boundary_acknowledged
        and has_speech_audio
        and _is_meaningful_authoritative_final(fallback_text)
    )


def _uses_online_final_warming(
    refinement: Any,
    fallback_text: str,
    *,
    boundary_acknowledged: bool,
    has_speech_audio: bool,
) -> bool:
    return (
        realtime_refiner_policy()["mode"] == "on_demand"
        and str(getattr(refinement, "status", "")) == "unavailable"
        and str(getattr(refinement, "reason", "")) == WARMING_REFINEMENT_REASON
        and boundary_acknowledged
        and has_speech_audio
        and _is_meaningful_authoritative_final(fallback_text)
    )


def _refinement_degradation_reason(
    refinement: Any,
    *,
    rejected_short_text: bool = False,
) -> str:
    """Classify a non-authoritative refinement without masking policy bypasses.

    ``online_only`` is an explicit resource policy, not a missing worker. Keep
    that reason distinct from an unavailable/failed offline worker so session
    diagnostics identify the actionable remediation. Text that was rejected by
    the semantic length guard remains a separate quality reason.
    """

    if rejected_short_text:
        return "offline_refinement_text_too_short"
    if (
        realtime_refiner_policy()["mode"] == "on_demand"
        and str(getattr(refinement, "status", "")) == "unavailable"
        and str(getattr(refinement, "reason", "")) == WARMING_REFINEMENT_REASON
    ):
        # An empty initial endpoint may demand preparation, but must not leave
        # a permanent model-failure blocker on later closed online utterances.
        return BACKGROUND_REFINEMENT_WARMING_REASON
    if str(getattr(refinement, "reason", "") or "").strip() == ONLINE_ONLY_REFINEMENT_REASON:
        return ONLINE_ONLY_REFINEMENT_REASON
    return "offline_refinement_unavailable"


def _exception_origin(error: BaseException) -> str:
    frames = traceback.extract_tb(error.__traceback__)
    if not frames:
        return "unknown"
    frame = frames[-1]
    return f"{Path(frame.filename).stem}.{frame.name}"


def _session_scoped_segment_id(session_id: str, segment_id: Any, *, fallback: str) -> str:
    raw_segment_id = str(segment_id or "").strip()
    if not raw_segment_id:
        return fallback
    if raw_segment_id.startswith(f"{session_id}_"):
        return raw_segment_id
    return f"{session_id}_{raw_segment_id}"


def _funasr_source_segment_id(session_id: str, event: dict[str, Any]) -> str:
    source_segment_id = event.get("source_segment_id") or event.get("segment_id")
    if not str(source_segment_id or "").strip():
        return ""
    return _session_scoped_segment_id(
        session_id,
        source_segment_id,
        fallback=f"stream_seg_{session_id}",
    )


def _dedupe_values(values: list[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _compact_cumulative_source_snapshots(
    events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep only the snapshots needed to restore the latest canonical projection."""

    latest_by_type: dict[str, int] = {}
    latest_reconciled_index: int | None = None
    for index, event in enumerate(events):
        event_type = str(event.get("event_type") or "")
        if event_type not in {"transcript_partial", "transcript_final"}:
            continue
        payload = dict(event.get("payload") or {})
        if not payload.get("source_snapshot_text"):
            continue
        latest_by_type[event_type] = index
        if payload.get("projection_reconciled"):
            latest_reconciled_index = index

    retained_indexes = set(latest_by_type.values())
    if latest_reconciled_index is not None:
        retained_indexes.add(latest_reconciled_index)

    compacted: list[dict[str, Any]] = []
    for index, event in enumerate(events):
        payload = dict(event.get("payload") or {})
        if index not in retained_indexes and payload.get("source_snapshot_text"):
            payload.pop("source_snapshot_text", None)
            compacted.append({**event, "payload": payload})
        else:
            compacted.append(event)
    return compacted


def _bound_streaming_projection_events(
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Keep a recent live projection window; V2 tables retain complete facts."""

    final_indexes = [index for index, event in enumerate(events) if event.get("event_type") == "final"]
    partial_indexes = [index for index, event in enumerate(events) if event.get("event_type") == "partial"]
    other_indexes = [index for index, event in enumerate(events) if event.get("event_type") not in {"final", "partial"}]
    retained_indexes = {
        *final_indexes[-LIVE_PROJECTION_MAX_FINALS:],
        *partial_indexes[-LIVE_PROJECTION_MAX_PARTIALS:],
        *other_indexes,
    }
    bounded = [event for index, event in enumerate(events) if index in retained_indexes]
    return bounded, max(0, len(events) - len(bounded))


def _normalize_client_stream_event(
    ev: dict[str, Any],
    *,
    l3_normalize_enabled: bool = True,
) -> dict[str, Any]:
    event = dict(ev)
    if event.get("event_type") in {"partial", "final", "revision"}:
        text = str(event.get("text") or "")
        if text:
            event["normalized_text"] = (
                str(event.get("normalized_text") or _normalize_text(text)) if l3_normalize_enabled else text
            )
    return event


def _recognizer_provider_metadata(recognizer: StreamRecognizer, *, configured_provider: str) -> dict[str, Any]:
    """Describe the recognizer that actually handled the stream.

    The websocket endpoint is a real product entry point, so a missing local
    ASR sidecar must not silently look like a real ASR session when it falls
    back to the deterministic test recognizer.
    """
    required_metadata = ("provider", "provider_mode", "is_mock", "fallback_used")
    missing_metadata = [name for name in required_metadata if not hasattr(recognizer, name)]
    provider = str(getattr(recognizer, "provider", configured_provider) or configured_provider)
    is_mock = bool(getattr(recognizer, "is_mock", provider in {"fake", "local_mock_asr"}))
    fallback_used = bool(getattr(recognizer, "fallback_used", is_mock))
    reasons = list(getattr(recognizer, "degradation_reasons", []) or [])
    if missing_metadata:
        is_mock = True
        fallback_used = True
        if "recognizer_metadata_missing" not in reasons:
            reasons.append("recognizer_metadata_missing")
    if fallback_used and not reasons:
        reasons.append("real_asr_sidecar_unavailable")
    provider_mode = str(getattr(recognizer, "provider_mode", "mock" if is_mock else "real"))
    if missing_metadata:
        provider_mode = "unknown"
    runtime_profile = {
        "profile": str(getattr(recognizer, "asr_profile", "") or ""),
        "inference_engine": str(getattr(recognizer, "inference_engine", "") or ""),
        "chunk_size": list(getattr(recognizer, "chunk_size", []) or []),
    }
    runtime_profile = {key: value for key, value in runtime_profile.items() if value}
    return {
        "provider": provider,
        "provider_mode": provider_mode,
        "is_mock": is_mock,
        "fallback_used": fallback_used,
        "degradation_reasons": reasons,
        **({"asr_runtime_profile": runtime_profile} if runtime_profile else {}),
    }


def _should_queue_stable_partial_candidate(text: str, ev: dict[str, Any]) -> bool:
    if ev.get("authoritative") is False:
        return False
    compact_text = _compact_text(text)
    if len(compact_text) < STABLE_PARTIAL_CANDIDATE_MIN_CHARS:
        return False
    try:
        confidence = float(ev.get("confidence", 0.0))
    except (TypeError, ValueError):
        return False
    if confidence < STABLE_PARTIAL_CANDIDATE_MIN_CONFIDENCE:
        return False
    lower = str(text or "").lower()
    return any(marker.lower() in lower for marker in STABLE_PARTIAL_CANDIDATE_MARKERS)


def _compact_text(text: str) -> str:
    return "".join(str(text or "").split())


def _should_block_recognizer(provider_metadata: dict[str, Any], *, allow_fake_fallback: bool) -> bool:
    if allow_fake_fallback:
        return False
    return (
        bool(provider_metadata.get("is_mock"))
        or bool(provider_metadata.get("fallback_used"))
        or str(provider_metadata.get("provider_mode") or "") != "real"
    )


def _blocked_recognizer_event(provider_metadata: dict[str, Any]) -> dict[str, Any]:
    reasons = list(provider_metadata.get("degradation_reasons") or [])
    if not reasons:
        reasons.append("real_asr_sidecar_unavailable")
    return {
        "event_type": "provider_error",
        "error_code": "real_asr_sidecar_unavailable",
        "message": "真实会议模式需要可用的本地实时 ASR；当前不会使用 fake fallback 生成会议文字。",
        "provider": provider_metadata.get("provider"),
        "provider_mode": provider_metadata.get("provider_mode"),
        "is_mock": bool(provider_metadata.get("is_mock")),
        "asr_fallback_used": bool(provider_metadata.get("fallback_used")),
        "degradation_reasons": reasons,
    }
