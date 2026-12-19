from __future__ import annotations

from .knowledge_context import source_evidence_state

from contextlib import contextmanager
from difflib import SequenceMatcher
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
from threading import RLock
import time
from typing import Any, Callable, Iterator, Mapping, Sequence
import unicodedata

from .application_schema import bootstrap_application_schema, fallback_meeting_title
from .coach_lifecycle import coach_decision_replaces_prior_intervention
from .coach_ui_render_receipt import publication_marker
from .meeting_state_extractor import extract_meeting_state
from .audio_assets import audio_chunk_journal_sha256, resolve_realtime_recording_layout
from .transcript_recovery_persistence import TranscriptRecoveryPersistence, order_transcript_for_reading
from .discussion_persistence import DiscussionPersistence, participation_request, validate_participation_current_need
from .discussion_state_diagnostics import sanitize_state_failure_output
from .recording_status import recording_attempt_failed, recording_needs_assembly
from .storage_governance import (
    ensure_private_directory,
    harden_private_file,
    harden_sqlite_files,
)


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


JOB_STATUSES = (
    "pending",
    "running",
    "retry_wait",
    "succeeded",
    "failed",
    "cancelled",
)

AGENT_WORK_ITEM_STATES = frozenset(
    {
        "proposed",
        "investigating",
        "waiting_for_evidence",
        "ready",
        "resolved",
        "dismissed",
        "expired",
        "failed",
        "superseded",
    }
)
AGENT_WORK_ITEM_EVIDENCE_RELATIONS = frozenset({"supporting", "contradicting", "trigger"})

DEFAULT_EVENT_PAGE_LIMIT = 200
MAX_EVENT_PAGE_LIMIT = 1_000
# A reservation protects the short crash window between handing work to the
# Pi runtime and committing ``meeting.intelligence.applied``. It is deliberately
# bounded so a crashed worker cannot suppress a meeting indefinitely.
MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS = 300_000
REALTIME_PROVIDER_RESERVATION_EVENT_TYPE = "meeting.realtime_provider.reservation"
REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE = "meeting.realtime_provider.reservation_finished"
# Episode inheritance is deliberately narrower than semantic topic matching.
# Only adjacent evidence from the same physical track and normalized speaker
# can share a realtime Provider cooldown identity.
REALTIME_COACH_EPISODE_CONTIGUOUS_GAP_MS = 8_000
MAX_REVIEW_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_NOTE_TITLE_CHARACTERS = 200
MAX_NOTE_BODY_BYTES = 256 * 1024
MAX_NOTE_EVIDENCE_ITEMS = 64
MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS = 4_000
REVIEW_JOB_KINDS = frozenset({"minutes", "approach", "index"})
REVIEW_DOCUMENT_KINDS = frozenset({"minutes", "decisions", "action_items", "risks", "transcript"})
# Keep a short coalescing window for bursty ASR finals without spending the
# majority of the ten-second realtime budget before the first worker claim.
# The absolute deadline and minimum execution reserve remain the hard guards.
INTELLIGENCE_DEBOUNCE_MS = 750
INTELLIGENCE_REALTIME_BUDGET_MS = 10_000
# Fast Answer remains visible while Pi deepens it asynchronously. This bounded
# background deadline includes queue/projection time and is independent of the
# live interruption cutoff; a failure must preserve the current readable answer.
INTELLIGENCE_DEEP_BUDGET_MS = 30_000
# Post-meeting derivations must not keep a durable row running forever when a
# gateway stalls.  The executor applies this deadline to the handler and the
# persistence claim path closes expired pending/retry rows after restarts.
REVIEW_JOB_DEADLINE_MS = 45_000
# Product-level coach usefulness cutoff. The application owns the timer; the
# persistence layer repeats the value only to enforce the late-card barrier.
def _coach_soft_delivery_cutoff_ms() -> int:
    raw = str(os.environ.get("MEETING_COPILOT_REALTIME_READY_CUTOFF_MS") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return 2_500
    return value if 1_000 <= value <= 10_000 else 2_500


COACH_SOFT_DELIVERY_CUTOFF_MS = _coach_soft_delivery_cutoff_ms()
# Keep enough wall-clock time for a provider response, evidence validation,
# and the SQLite projection after a coalesced batch becomes runnable.
INTELLIGENCE_MIN_EXECUTION_BUDGET_MS = 5_000
INTELLIGENCE_MAX_BATCH_SEGMENTS = 8
INTELLIGENCE_TIMING_SCHEMA_VERSION = "meeting_copilot.realtime_intelligence_timing.v1"
SEMANTIC_PARAGRAPH_PROJECTION_VERSION = 2
SEMANTIC_PARAGRAPH_GAP_MS = 3_500
SEMANTIC_PARAGRAPH_MIN_DURATION_MS = 15_000
SEMANTIC_PARAGRAPH_TARGET_MAX_DURATION_MS = 45_000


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
SEMANTIC_PARAGRAPH_HARD_MAX_DURATION_MS = 60_000
SEMANTIC_PARAGRAPH_TARGET_MAX_CHARACTERS = 220
SEMANTIC_PARAGRAPH_HARD_MAX_CHARACTERS = 280
SEMANTIC_PARAGRAPH_MIN_SENTENCES = 2
SEMANTIC_PARAGRAPH_TARGET_MAX_SENTENCES = 5
_SEMANTIC_SENTENCE_END_RE = re.compile(r"[。！？!?；;：:]+(?:[”’\"']+)?")
IMPORT_JOB_STAGES = (
    "reading",
    "normalizing",
    "transcribing",
    "correcting",
    "reviewing",
    "completed",
)
TITLE_SOURCES = frozenset({"ai", "fallback", "import", "migration", "user"})
DATA_DELETION_SCOPES = frozenset({"recording", "derived", "transcript", "all"})
DATA_DELETION_TRIGGERS = frozenset({"user", "retention", "system"})
RETENTION_POLICIES = frozenset(
    {
        "local_until_user_deletes",
        "manual_only",
        "30_days",
        "90_days",
        "365_days",
    }
)
RETENTION_POLICY_DAYS = {
    "30_days": 30,
    "90_days": 90,
    "365_days": 365,
}
DEFAULT_RETENTION_POLICY = "local_until_user_deletes"
DUAL_RECORDING_TRACKS = frozenset({"microphone", "system_audio"})
TRANSCRIPT_SOURCE_TRACKS = frozenset({*DUAL_RECORDING_TRACKS, "uploaded_file"})
SOURCE_DUPLICATE_MIN_TEXT_CHARS = 6
SOURCE_DUPLICATE_MIN_SIMILARITY = 0.88
SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS = 1_500
MIN_RETENTION_RUN_INTERVAL_MS = 24 * 60 * 60 * 1_000
_DOCUMENT_KIND_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_TITLE_FORBIDDEN_PATTERN = re.compile(r"[\x00-\x1f\x7f/\\]")
_MANAGED_MEETING_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SPEAKER_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SPEAKER_LABEL_FORBIDDEN_PATTERN = re.compile(r"[\x00-\x1f\x7f]")
_REALTIME_PROVIDER_IDENTITY_PATTERN = re.compile(r"[0-9a-f]{64}")
_REALTIME_PROVIDER_CIRCUIT_COLUMNS = (
    "state",
    "failure_count",
    "last_failure_class",
    "opened_at_ms",
    "open_until_ms",
    "backoff_source",
    "half_open_permit_token",
    "half_open_lease_until_ms",
    "epoch",
    "revision",
    "updated_at_ms",
)
PUBLIC_JOB_ERROR_CLASSES = frozenset(
    {
        "ConnectionError",
        "CorrectionProjectionFailed",
        "AutomaticCoachCorrectionDeferred",
        "CorrectionProviderPriorityDeferred",
        "CorrectionProviderAvailabilityDeferred",
        "CorrectionLaneCapacityDeferred",
        "DeferredCorrection",
        "meeting_ended",
        "NonRetryableProviderError",
        "ProviderRuntimeNotConfiguredDeferred",
        "correction_provider_budget_exhausted",
        "correction_provider_rates_not_configured",
        "correction_blocked_by_asr_quality",
        "correction_batch_mapping_invalid",
        "correction_empty_text",
        "correction_batch_marker_in_text",
        "correction_empty_semantic_text",
        "correction_length_ratio_out_of_bounds",
        "correction_meeting_fact_changed",
        "correction_speech_mode_changed",
        "correction_text_similarity_too_low",
        "correction_result_rejected",
        "correction_not_evaluated",
        "correction_disabled_by_setting",
        "correction_usage_record_failed",
        "correction_terminology_changed_after_response",
        "correction_post_response_failed",
        "degraded_asr_session",
        "ReservationChanged",
        "TranscriptRevisionIdentityConflict",
        "TimeoutError",
        "deadline_exceeded",
        "evidence_superseded",
        "discussion_evidence_revised",
        "discussion_sources_changed",
        "discussion_basis_changed",
        "discussion_topic_changed",
        "discussion_constraints_changed",
        "discussion_attention_changed",
        "discussion_coalesced",
        "preempted_by_user_request",
        "intelligence_validation_evidence",
        "intelligence_validation_semantic_safety",
        "intelligence_validation_stale",
        "intelligence_validation_structural",
        "intelligence_validation_truncated",
        "job_failed",
        "lease_expired",
        "provider_429",
        "provider_502",
        "provider_timeout",
        "provider_transport",
        "provider_not_synced",
        "post_meeting_source_missing",
        "post_meeting_source_ineligible",
        "post_meeting_provider_ineligible",
        "post_meeting_provider_auth_invalid",
        "post_meeting_provider_unavailable",
        "post_meeting_request_invalid",
    }
)




def _required(value: str, field: str) -> str:
    normalized = str(value or "").strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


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


def _validated_speaker_id(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip()
    if not _SPEAKER_ID_PATTERN.fullmatch(normalized):
        raise ValueError(
            "speaker_id must be 1-128 characters using letters, numbers, dot, underscore, colon, or hyphen"
        )
    return normalized


def _validated_speaker_confidence(
    value: float | None,
    *,
    speaker_id: str | None,
) -> float | None:
    if value is None:
        return None
    if speaker_id is None:
        raise ValueError("speaker_confidence requires speaker_id")
    if isinstance(value, bool):
        raise ValueError("speaker_confidence must be a number between 0 and 1")
    try:
        normalized = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("speaker_confidence must be a number between 0 and 1") from exc
    if not math.isfinite(normalized) or not 0 <= normalized <= 1:
        raise ValueError("speaker_confidence must be a number between 0 and 1")
    return normalized


def _validated_transcript_source_track(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if not normalized:
        return None
    if normalized not in TRANSCRIPT_SOURCE_TRACKS:
        raise ValueError(f"source_track must be one of {sorted(TRANSCRIPT_SOURCE_TRACKS)}")
    return normalized


def _source_duplicate_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return "".join(character for character in normalized if character.isalnum())


def _source_duplicate_similarity(left: str, right: str) -> float:
    normalized_left = _source_duplicate_text(left)
    normalized_right = _source_duplicate_text(right)
    if min(len(normalized_left), len(normalized_right)) < SOURCE_DUPLICATE_MIN_TEXT_CHARS:
        return 0.0
    ratio = SequenceMatcher(None, normalized_left, normalized_right, autojunk=False).ratio()
    shorter, longer = sorted((normalized_left, normalized_right), key=len)
    containment = len(shorter) / len(longer) if shorter in longer else 0.0
    return max(ratio, containment)


def _source_duplicate_timeline_matches(
    *,
    started_at_ms: int | None,
    ended_at_ms: int | None,
    candidate_started_at_ms: int | None,
    candidate_ended_at_ms: int | None,
) -> bool:
    if None in (
        started_at_ms,
        ended_at_ms,
        candidate_started_at_ms,
        candidate_ended_at_ms,
    ):
        return False
    start = int(started_at_ms)
    end = max(start, int(ended_at_ms))
    candidate_start = int(candidate_started_at_ms)
    candidate_end = max(candidate_start, int(candidate_ended_at_ms))
    return (
        start <= candidate_end + SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS
        and candidate_start <= end + SOURCE_DUPLICATE_MAX_TIMELINE_SKEW_MS
    )


def _validated_speaker_label(value: str) -> str:
    normalized = " ".join(str(value or "").split())
    if not normalized:
        raise ValueError("speaker_label must not be empty")
    if len(normalized) > 80:
        raise ValueError("speaker_label must not exceed 80 characters")
    if _SPEAKER_LABEL_FORBIDDEN_PATTERN.search(normalized):
        raise ValueError("speaker_label contains forbidden control characters")
    return normalized


def _validated_title(value: Any) -> str:
    normalized = " ".join(str(value or "").split())
    if not normalized:
        raise ValueError("title must not be empty")
    if len(normalized) > 200:
        raise ValueError("title must not exceed 200 characters")
    if _TITLE_FORBIDDEN_PATTERN.search(normalized):
        raise ValueError("title contains path-unsafe or control characters")
    return normalized


def _validated_title_source(value: Any) -> str:
    normalized = _required(str(value or ""), "title_source").lower()
    if normalized not in TITLE_SOURCES:
        raise ValueError(f"title_source must be one of {sorted(TITLE_SOURCES)}")
    return normalized


def _validated_document_kind(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if not _DOCUMENT_KIND_PATTERN.fullmatch(normalized):
        raise ValueError("document_kind must use lowercase letters, digits, and underscores")
    if normalized not in REVIEW_DOCUMENT_KINDS:
        raise ValueError(f"document_kind must be one of {sorted(REVIEW_DOCUMENT_KINDS)}")
    return normalized


def _validated_import_stage(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in IMPORT_JOB_STAGES:
        raise ValueError(f"stage must be one of {list(IMPORT_JOB_STAGES)}")
    return normalized


def _validated_deletion_scope(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in DATA_DELETION_SCOPES:
        raise ValueError(f"deletion_scope must be one of {sorted(DATA_DELETION_SCOPES)}")
    return normalized


def _validated_deletion_trigger(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in DATA_DELETION_TRIGGERS:
        raise ValueError(f"requested_by must be one of {sorted(DATA_DELETION_TRIGGERS)}")
    return normalized


def _validated_retention_policy(value: Any) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in RETENTION_POLICIES:
        raise ValueError(f"retention_policy must be one of {sorted(RETENTION_POLICIES)}")
    return normalized


def _validated_managed_paths(
    *,
    meeting_id: str,
    deletion_scope: str,
    managed_paths: list[str],
) -> list[str]:
    if not _MANAGED_MEETING_ID_PATTERN.fullmatch(meeting_id):
        raise ValueError("meeting_id is unsafe for managed deletion paths")
    normalized_paths: list[str] = []
    for value in managed_paths:
        path = _required(value, "managed_path")
        if "\\" in path:
            raise ValueError("managed_path must use POSIX separators")
        raw = PurePosixPath(path)
        parts = raw.parts
        is_audio_root = parts == ("audio_assets", meeting_id)
        is_import_root = parts == ("imports", meeting_id)
        is_preparation = parts == ("meeting_preparation", f"{meeting_id}.json")
        if (
            raw.is_absolute()
            or "." in parts
            or ".." in parts
            or not (is_audio_root or is_import_root or is_preparation)
        ):
            raise ValueError("managed_path is outside the meeting-owned data roots")
        normalized_paths.append(raw.as_posix())
    normalized_paths = sorted(set(normalized_paths))
    if deletion_scope in {"derived", "transcript"} and normalized_paths:
        raise ValueError(f"{deletion_scope} deletion must not include managed file paths")
    if deletion_scope in {"recording", "all"}:
        unexpected = [
            path
            for path in normalized_paths
            if path
            not in {
                f"audio_assets/{meeting_id}",
                f"imports/{meeting_id}",
                f"meeting_preparation/{meeting_id}.json",
            }
        ]
        if unexpected:
            raise ValueError("recording deletion contains an unsupported managed path")
    return normalized_paths


def _public_job_error_class(value: Any) -> str | None:
    normalized = str(value or "").strip()
    if not normalized:
        return None
    return normalized if normalized in PUBLIC_JOB_ERROR_CLASSES else "job_failed"


def _public_job_error_message(value: Any) -> str | None:
    error_class = _public_job_error_class(value)
    if error_class is None:
        return None
    messages = {
        "AutomaticCoachCorrectionDeferred": "正在等待本场文字校对，完成后继续分析。",
        "ProviderRuntimeNotConfiguredDeferred": "AI 模型尚未连接，连接后可重试。",
        "correction_provider_rates_not_configured": "转写精修未配置价格费率，已保留原始文字。",
        "correction_provider_budget_exhausted": "转写精修预算已用尽，已保留原始文字。",
        "correction_blocked_by_asr_quality": "转写质量未达到精修安全门槛，已保留原始文字。",
        "degraded_asr_session": "实时转写链路存在质量降级，未执行精修，已保留原始文字。",
        "CorrectionProviderPriorityDeferred": "实时教练优先处理中，转写精修将在其结束后继续。",
        "CorrectionProviderAvailabilityDeferred": "AI校对暂不可用，识别原文已保存，等待后续恢复检查。",
        "CorrectionLaneCapacityDeferred": "转写精修通道正在处理其他精修任务，将在通道空闲后继续。",
        "provider_not_synced": "AI 配置尚未同步到本地运行时。",
        "provider_429": "AI 服务当前限流，请稍后重试。",
        "provider_502": "AI 中转站暂时不可用，已保留原始文字。",
        "provider_timeout": "AI 中转站响应超时，已保留原始文字。",
        "provider_transport": "无法连接 AI 中转站，已保留原始文字。",
        "correction_disabled_by_setting": "本段未开启大模型校对，已保留识别文字。",
        "correction_usage_record_failed": "AI 已返回校对结果，但本地用量记录未确认，已保留识别原文。",
        "correction_terminology_changed_after_response": "校对期间已确认术语发生变化，已保留识别原文。",
        "correction_post_response_failed": "AI 已返回，本地校对结果未能安全保存，已保留识别原文。",
        "ConnectionError": "无法连接 AI 服务，请检查网络后重试。",
        "TimeoutError": "AI 服务响应超时，请重试。",
        "deadline_exceeded": "任务等待时间过长，已停止本轮处理。",
        "meeting_ended": "会议已结束，未开始的实时教练任务已停止。",
        "discussion_evidence_revised": "校对已更新原文，旧版本理解已取消，等待核对新版本。",
        "discussion_sources_changed": "资料来源已更新，旧版本分析已取消。",
        "discussion_basis_changed": "讨论依据已更新，旧版本分析已取消。",
        "discussion_topic_changed": "当前话题已变化，旧话题分析已取消。",
        "discussion_constraints_changed": "讨论条件已更新，旧版本分析已取消。",
        "discussion_attention_changed": "当前讨论重点已更新，旧建议已取消，等待新的参与机会。",
        "discussion_coalesced": "已有较新分析接替，本轮后台任务已合并。",
        "preempted_by_user_request": "正在优先处理你的主动请求，本轮后台分析已取消。",
        "job_failed": "本轮 AI 处理失败，原始录音和文字已保留。",
        "post_meeting_source_missing": "会议识别素材缺失，请确认已保存识别文字后再试。",
        "post_meeting_source_ineligible": "当前会议来源不满足整理条件，原文已保留。",
        "post_meeting_provider_ineligible": "当前 AI 配置不支持正式整理，请修改配置后再试。",
        "post_meeting_provider_auth_invalid": "AI 服务拒绝身份验证，请修改配置后再试。",
        "post_meeting_provider_unavailable": "AI 服务暂时不可用，请稍后重试。",
        "post_meeting_request_invalid": "本轮整理请求无法执行，请核对会议素材和 AI 配置后再试。",
    }
    if error_class == "correction_not_evaluated":
        return "校对任务已结束，此段尚未取得有效校对结果，已保留原文，可重新校对。"
    if error_class.startswith("intelligence_validation_"):
        return "AI 返回内容未通过证据校验，未写入会议事实。"
    if error_class in {
        "correction_batch_mapping_invalid", "correction_empty_text", "correction_batch_marker_in_text",
        "correction_empty_semantic_text", "correction_length_ratio_out_of_bounds", "correction_meeting_fact_changed",
        "correction_speech_mode_changed", "correction_text_similarity_too_low", "correction_result_rejected",
    }:
        return "精修结果未通过原意与事实校验，已保留原稿，可核对后重试。"
    return messages.get(error_class, "本轮 AI 处理失败，可重试。")


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _positive_int_or_error(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise IntelligenceProjectionError(f"{field} must be a positive integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError) as exc:
        raise IntelligenceProjectionError(f"{field} must be a positive integer") from exc
    if normalized <= 0:
        raise IntelligenceProjectionError(f"{field} must be a positive integer")
    return normalized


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


def _normalized_realtime_provider_attempt_token(value: Any) -> str | None:
    """Normalize the opaque token that fences one reservation attempt."""

    normalized = str(value or "").strip()
    if not normalized:
        return None
    if len(normalized) > 256:
        raise ValueError("attempt_token must be at most 256 characters")
    return normalized


def _normalized_realtime_provider_attempt_generation(value: Any) -> int | None:
    """Normalize a persisted reservation generation without accepting bools."""

    if value is None or isinstance(value, bool):
        return None
    try:
        normalized = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized if normalized > 0 else None


def transcript_evidence_hash(segment_id: str, normalized_text: str) -> str:
    """Return the canonical evidence identity for one transcript revision."""

    segment_id = _required(segment_id, "segment_id")
    normalized_text = _required(normalized_text, "normalized_text")
    return hashlib.sha256(f"{segment_id}\x1f{normalized_text}".encode("utf-8")).hexdigest()


class StaleEvidenceError(RuntimeError):
    """A durable operation referenced a transcript revision that no longer exists."""

    retryable = False


class TranscriptRevisionIdentityConflict(RuntimeError):
    """One revision id was reused for a different target, version, or result."""

    retryable = False


class JobLeaseLostError(RuntimeError):
    """A streaming side effect arrived after its durable job lease was lost."""

    retryable = False


class MeetingDeletedError(RuntimeError):
    """A durable deletion fence rejected a late meeting write."""

    retryable = False


class RecordingRecoveryConflict(RuntimeError):
    """A capture resumed after recovery selected an expired lease snapshot."""

    retryable = True


class IntelligenceProjectionError(RuntimeError):
    """A structured intelligence result failed the durable evidence barrier."""

    retryable = False


class IntelligenceEvidenceSuperseded(IntelligenceProjectionError):
    """The transcript changed while an intelligence request was in flight."""

    superseded = True


class IntelligenceDeadlineExceeded(IntelligenceProjectionError):
    """An intelligence response arrived after its realtime usefulness window."""

    superseded = True


class ReviewDocumentConflict(RuntimeError):
    def __init__(self, *, expected_revision: int, current_document: Mapping[str, Any] | None) -> None:
        current_revision = int(current_document["revision"]) if current_document is not None else 0
        super().__init__(f"review document revision conflict: expected {expected_revision}, current {current_revision}")
        self.expected_revision = int(expected_revision)
        self.current_revision = current_revision
        self.current_document = dict(current_document) if current_document is not None else None


class ReviewSourceChangedError(RuntimeError):
    """Retry against fresh source instead of labeling late AI output current."""

    durable_error_class = "review_source_changed"


class SpeakerLabelConflict(ValueError):
    """A manual speaker label is already assigned within the same meeting."""


class SpeakerAttributionConflict(ValueError):
    """A speaker attribution identity was replayed with different content."""


class SpeakerAttributionRevisionConflict(ValueError):
    """A speaker attribution arrived after a newer segment projection exists."""


class V2Persistence(DiscussionPersistence, TranscriptRecoveryPersistence):
    """Additive normalized persistence and durable outbox/job storage.

    Normalized rows are the source of truth. ``meeting_events`` is an outbox
    used to notify consumers after the owning transaction commits; it is not a
    second event-sourced copy of meeting state.
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        semantic_projection_mode: str = "legacy",
        projection_clock_ms: Callable[[], int] | None = None,
        intelligence_debounce_ms: int | None = None,
    ) -> None:
        normalized_semantic_projection_mode = str(semantic_projection_mode or "").strip().lower()
        if normalized_semantic_projection_mode not in {"legacy", "llm_first"}:
            raise ValueError("semantic_projection_mode must be legacy or llm_first")
        self.semantic_projection_mode = normalized_semantic_projection_mode
        resolved_intelligence_debounce_ms = (
            INTELLIGENCE_DEBOUNCE_MS
            if intelligence_debounce_ms is None
            else int(intelligence_debounce_ms)
        )
        if not 0 <= resolved_intelligence_debounce_ms <= INTELLIGENCE_DEBOUNCE_MS:
            raise ValueError(
                "intelligence_debounce_ms must be between 0 and "
                f"{INTELLIGENCE_DEBOUNCE_MS}"
            )
        self.intelligence_debounce_ms = resolved_intelligence_debounce_ms
        self._projection_clock_ms = projection_clock_ms
        self.database_path = Path(database_path).expanduser().resolve()
        ensure_private_directory(self.database_path.parent)
        self._lock = RLock()
        self._closed = False
        bootstrap_application_schema(self.database_path)
        harden_private_file(self.database_path)
        self._conn = sqlite3.connect(
            str(self.database_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            harden_sqlite_files(self.database_path)
            self._migrate_pinned_ask_notes()
            self._migrate_source_less_replay_duplicates()
            self._migrate_semantic_paragraph_projection()
        except BaseException:
            self._conn.close()
            self._closed = True
            raise

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._conn.close()
            self._closed = True

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        with self._lock:
            if self._closed:
                raise RuntimeError("V2Persistence is closed")
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            try:
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def transact_realtime_provider_circuit(
        self,
        identity_key: str,
        mutation: Callable[
            [dict[str, Any] | None],
            tuple[Mapping[str, Any], Any],
        ],
    ) -> Any:
        """Atomically read, mutate, and persist one Provider circuit row.

        The synchronous callback runs while ``BEGIN IMMEDIATE`` owns SQLite's
        write reservation. Half-open admission and permit completion therefore
        share one compare-and-swap boundary across repository instances.
        """

        normalized_identity = str(identity_key or "").strip().lower()
        if _REALTIME_PROVIDER_IDENTITY_PATTERN.fullmatch(normalized_identity) is None:
            raise ValueError("realtime Provider identity must be a full SHA-256 digest")
        if not callable(mutation):
            raise TypeError("realtime Provider circuit mutation must be callable")

        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM realtime_provider_circuits WHERE identity_key = ?",
                (normalized_identity,),
            ).fetchone()
            next_state, result = mutation(dict(row) if row is not None else None)
            if not isinstance(next_state, Mapping):
                raise TypeError("realtime Provider circuit mutation must return a state mapping")
            values = dict(next_state)
            try:
                parameters = [
                    normalized_identity,
                    *(values[column] for column in _REALTIME_PROVIDER_CIRCUIT_COLUMNS),
                ]
            except KeyError as exc:
                raise ValueError(
                    f"realtime Provider circuit state is missing {exc.args[0]}"
                ) from exc
            self._conn.execute(
                "INSERT INTO realtime_provider_circuits ("
                "identity_key, state, failure_count, last_failure_class, opened_at_ms, "
                "open_until_ms, backoff_source, half_open_permit_token, "
                "half_open_lease_until_ms, epoch, revision, updated_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(identity_key) DO UPDATE SET "
                "state = excluded.state, failure_count = excluded.failure_count, "
                "last_failure_class = excluded.last_failure_class, "
                "opened_at_ms = excluded.opened_at_ms, "
                "open_until_ms = excluded.open_until_ms, "
                "backoff_source = excluded.backoff_source, "
                "half_open_permit_token = excluded.half_open_permit_token, "
                "half_open_lease_until_ms = excluded.half_open_lease_until_ms, "
                "epoch = excluded.epoch, revision = excluded.revision, "
                "updated_at_ms = excluded.updated_at_ms",
                parameters,
            )
        return result

    @staticmethod
    def _realtime_provider_attempt_token(
        *,
        meeting_id: str,
        reservation_id: str,
        job_id: str,
        attempt_generation: int,
        reserved_at_ms: int,
        expires_at_ms: int,
    ) -> str:
        """Derive a stable opaque fence for one reservation lifecycle.

        The generation is included in the digest so reusing an id after its
        TTL always yields a different token, even when every other request
        field is identical.  A deterministic token also lets a worker recover
        the same active reservation after a response-loss/retry window.
        """

        return hashlib.sha256(
            "\x1f".join(
                (
                    meeting_id,
                    reservation_id,
                    job_id,
                    str(attempt_generation),
                    str(reserved_at_ms),
                    str(expires_at_ms),
                )
            ).encode("utf-8")
        ).hexdigest()

    def _next_realtime_provider_attempt_generation_locked(
        self,
        meeting_id: str,
        reservation_id: str,
    ) -> int:
        """Return the next lifecycle generation for one reusable id.

        Older databases did not persist a generation. Counting their reserve
        events keeps the first migrated attempt fenced as generation one and
        still makes every subsequent reuse strictly newer.
        """

        rows = self._conn.execute(
            "SELECT payload_json FROM meeting_events "
            "WHERE meeting_id = ? AND type = ? ORDER BY seq",
            (meeting_id, REALTIME_PROVIDER_RESERVATION_EVENT_TYPE),
        ).fetchall()
        generation = 0
        reserve_count = 0
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            if str(payload.get("reservation_id") or "").strip() != reservation_id:
                continue
            reserve_count += 1
            parsed = _normalized_realtime_provider_attempt_generation(
                payload.get("attempt_generation")
            )
            if parsed is not None:
                generation = max(generation, parsed)
        return max(generation, reserve_count) + 1

    def _realtime_provider_reservation_states_locked(
        self,
        meeting_id: str,
    ) -> dict[str, dict[str, Any]]:
        """Replay reservation events into the latest state for each reservation."""

        rows = self._conn.execute(
            "SELECT seq, type, payload_json FROM meeting_events "
            "WHERE meeting_id = ? AND type IN (?, ?) ORDER BY seq",
            (
                meeting_id,
                REALTIME_PROVIDER_RESERVATION_EVENT_TYPE,
                REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
            ),
        ).fetchall()
        states: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            reservation_id = str(payload.get("reservation_id") or "").strip()
            if not reservation_id:
                continue
            if row["type"] == REALTIME_PROVIDER_RESERVATION_EVENT_TYPE:
                if str(payload.get("status") or "reserved") != "reserved":
                    continue
                states[reservation_id] = {
                    **dict(payload),
                    "status": "reserved",
                    "event_seq": int(row["seq"]),
                }
                continue
            current = states.get(reservation_id)
            try:
                current_token = (
                    _normalized_realtime_provider_attempt_token(current.get("attempt_token"))
                    if isinstance(current, Mapping)
                    else None
                )
                finish_token = _normalized_realtime_provider_attempt_token(
                    payload.get("attempt_token")
                )
            except ValueError:
                # A malformed historical payload must not make the entire
                # meeting snapshot unreadable. Treat that finish as stale.
                continue
            # A reservation id may be reused after its TTL. A finish from the
            # old provider call must never close the newer lifecycle. Legacy
            # finish events without a token are accepted only while the latest
            # lifecycle is also legacy; tokenized lifecycles are fenced.
            if current_token is not None and finish_token != current_token:
                continue
            if current_token is None and finish_token is not None:
                continue
            current = dict(current or {})
            current.update(
                {
                    "reservation_id": reservation_id,
                    "status": str(payload.get("status") or "finished"),
                    "finish_reason": str(payload.get("reason") or ""),
                    "finished_at_ms": payload.get("finished_at_ms"),
                    "event_seq": int(row["seq"]),
                }
            )
            # Preserve the identifying fields even when a finish event is the
            # only event visible after an interrupted migration.
            for key in (
                "job_id",
                "episode_ids",
                "episode_descriptors",
                "candidate_keys",
                "priority",
                "reserved_at_ms",
                "expires_at_ms",
                "attempt_generation",
                "attempt_token",
                "superseded_by",
            ):
                if key in payload:
                    current[key] = payload[key]
            states[reservation_id] = current
        return states

    def _active_realtime_provider_reservations_locked(
        self,
        meeting_id: str,
        *,
        now_ms: int,
    ) -> dict[str, dict[str, Any]]:
        active: dict[str, dict[str, Any]] = {}
        for reservation_id, payload in self._realtime_provider_reservation_states_locked(meeting_id).items():
            if str(payload.get("status") or "") != "reserved":
                continue
            try:
                expires_at_ms = int(payload.get("expires_at_ms"))
            except (TypeError, ValueError, OverflowError):
                continue
            if expires_at_ms > now_ms:
                active[reservation_id] = payload
        return active

    @staticmethod
    def _public_realtime_provider_reservation(
        payload: Mapping[str, Any],
        *,
        now_ms: int,
    ) -> dict[str, Any]:
        """Expose a bounded reservation view with a derived terminal state."""

        result = {
            key: payload.get(key)
            for key in (
                "reservation_id",
                "job_id",
                "episode_ids",
                "candidate_keys",
                "priority",
                "attempt_generation",
                "attempt_token",
                "reserved_at_ms",
                "expires_at_ms",
                "finished_at_ms",
                "finish_reason",
                "superseded_by",
                "event_seq",
            )
            if key in payload
        }
        status = str(payload.get("status") or "unknown")
        result["status"] = status
        result["active"] = status == "reserved"
        result["expired"] = False
        if status == "reserved":
            try:
                expires_at_ms = int(payload.get("expires_at_ms"))
            except (TypeError, ValueError, OverflowError):
                expires_at_ms = None
            if expires_at_ms is not None and expires_at_ms <= now_ms:
                result.update(
                    {
                        "status": "expired",
                        "active": False,
                        "expired": True,
                        "finish_reason": str(payload.get("finish_reason") or "ttl_expired"),
                    }
                )
        return result

    def realtime_provider_reservation_snapshot(
        self,
        meeting_id: str,
        *,
        now_ms: int | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Return latest reservation state for the public read model.

        The returned status is replay-derived, rather than copied from an
        earlier ``coach_decision.provider_reservation`` envelope. In
        particular, a finish event appended after ``meeting.intelligence.applied``
        is visible immediately, and an un-finished reservation past its TTL is
        reported as ``expired``.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        normalized_now_ms = (
            max(0, int(now_ms))
            if now_ms is not None
            else time.time_ns() // 1_000_000
        )
        with self._lock:
            states = self._realtime_provider_reservation_states_locked(meeting_id)
            return {
                reservation_id: self._public_realtime_provider_reservation(
                    payload,
                    now_ms=normalized_now_ms,
                )
                for reservation_id, payload in states.items()
            }

    @staticmethod
    def _realtime_provider_reservation_ids(
        values: Any,
        *,
        field: str,
    ) -> list[str]:
        if values is None:
            return []
        if isinstance(values, (str, bytes)):
            values = [values]
        try:
            iterator = iter(values)
        except TypeError as exc:
            raise ValueError(f"{field} must be a sequence of strings") from exc
        normalized: list[str] = []
        for value in iterator:
            item = str(value or "").strip()
            if not item:
                continue
            if len(item) > 256:
                raise ValueError(f"{field} values must be at most 256 characters")
            if item not in normalized:
                normalized.append(item)
        return sorted(normalized)

    def reserve_realtime_provider_attempt(
        self,
        *,
        meeting_id: str,
        job_id: str,
        reservation_id: str,
        episode_ids: Any,
        episode_descriptors: Any = None,
        candidate_keys: Any,
        priority: int,
        reserved_at_ms: int,
        expires_at_ms: int,
    ) -> dict[str, Any]:
        """Atomically reserve a Pi attempt for a discourse episode.

        Reservations are represented as ordinary meeting outbox events so they
        survive a process restart without another schema migration. The
        transaction replays the current reservation state before deciding, which
        prevents two independent workers from both starting the same episode.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        reservation_id = _required(reservation_id, "reservation_id")
        if len(reservation_id) > 256:
            raise ValueError("reservation_id must be at most 256 characters")
        normalized_episode_ids = self._realtime_provider_reservation_ids(
            episode_ids,
            field="episode_ids",
        )
        normalized_candidate_keys = self._realtime_provider_reservation_ids(
            candidate_keys,
            field="candidate_keys",
        )
        if episode_descriptors is None:
            normalized_episode_descriptors: list[dict[str, Any]] = []
        elif isinstance(episode_descriptors, Mapping) or isinstance(
            episode_descriptors, (str, bytes)
        ):
            raise ValueError("episode_descriptors must be a sequence of objects")
        else:
            try:
                raw_episode_descriptors = list(episode_descriptors)
            except TypeError as exc:
                raise ValueError(
                    "episode_descriptors must be a sequence of objects"
                ) from exc
            normalized_episode_descriptors = []
            for raw_descriptor in raw_episode_descriptors:
                descriptor = _normalized_coach_episode_descriptor(raw_descriptor)
                if descriptor is None:
                    raise ValueError("episode_descriptors contains an invalid descriptor")
                if descriptor["episode_id"] not in normalized_episode_ids:
                    raise ValueError(
                        "episode_descriptors must reference one of episode_ids"
                    )
                if descriptor not in normalized_episode_descriptors:
                    normalized_episode_descriptors.append(descriptor)
            normalized_episode_descriptors.sort(
                key=lambda item: (item["episode_id"], item["episode_anchor_start_ms"])
            )
        if not normalized_episode_ids and not normalized_candidate_keys:
            raise ValueError("a realtime Provider reservation needs an episode or candidate key")
        if isinstance(priority, bool):
            raise ValueError("priority must be an integer")
        try:
            normalized_priority = int(priority)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("priority must be an integer") from exc
        if normalized_priority < 0:
            raise ValueError("priority must be non-negative")
        normalized_reserved_at_ms = max(0, int(reserved_at_ms))
        normalized_expires_at_ms = max(0, int(expires_at_ms))
        if normalized_expires_at_ms <= normalized_reserved_at_ms:
            raise ValueError("expires_at_ms must be after reserved_at_ms")
        if normalized_expires_at_ms - normalized_reserved_at_ms > MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS:
            raise ValueError(
                f"realtime Provider reservation TTL must be at most {MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS}ms"
            )

        requested_payload = {
            "reservation_id": reservation_id,
            "job_id": job_id,
            "episode_ids": normalized_episode_ids,
            "episode_descriptors": normalized_episode_descriptors,
            "candidate_keys": normalized_candidate_keys,
            "priority": normalized_priority,
            "reserved_at_ms": normalized_reserved_at_ms,
            "expires_at_ms": normalized_expires_at_ms,
            "status": "reserved",
        }

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            now_ms = normalized_reserved_at_ms
            active = self._active_realtime_provider_reservations_locked(
                meeting_id,
                now_ms=now_ms,
            )
            existing = active.get(reservation_id)
            if existing is not None:
                if str(existing.get("job_id") or "") != job_id:
                    raise ValueError("reservation_id is already owned by another job")
                try:
                    existing_priority = int(existing.get("priority") or 0)
                except (TypeError, ValueError, OverflowError):
                    existing_priority = 0
                # A retry of the same job is idempotent. A higher-priority
                # retry is allowed to replace the payload and extend its TTL.
                if normalized_priority <= existing_priority:
                    return {
                        **dict(existing),
                        "reserved": True,
                        "idempotent": True,
                        "conflict": None,
                    }

            # Allocate a new lifecycle fence only after the idempotent retry
            # path above. This keeps retries stable while ensuring a TTL reuse
            # (or a higher-priority replacement) cannot share the old token.
            attempt_generation = self._next_realtime_provider_attempt_generation_locked(
                meeting_id,
                reservation_id,
            )
            requested_payload.update(
                {
                    "attempt_generation": attempt_generation,
                    "attempt_token": self._realtime_provider_attempt_token(
                        meeting_id=meeting_id,
                        reservation_id=reservation_id,
                        job_id=job_id,
                        attempt_generation=attempt_generation,
                        reserved_at_ms=normalized_reserved_at_ms,
                        expires_at_ms=normalized_expires_at_ms,
                    ),
                }
            )

            for other_id, other in active.items():
                if other_id == reservation_id:
                    continue
                if str(other.get("job_id") or "") == job_id:
                    return {
                        **dict(other),
                        "reserved": True,
                        "idempotent": True,
                        "conflict": None,
                    }
            requested_episodes = set(normalized_episode_ids)
            requested_candidates = set(normalized_candidate_keys)
            superseded: list[dict[str, Any]] = []
            if existing is not None:
                # This is a higher-priority retry of the same reservation id.
                # Emit an explicit finish before the replacement reserve event
                # so replay can distinguish both lifecycles.
                superseded.append(
                    {
                        "reservation_id": reservation_id,
                        "job_id": str(existing.get("job_id") or ""),
                        "priority": int(existing.get("priority") or 0),
                        "attempt_generation": existing.get("attempt_generation"),
                        "attempt_token": existing.get("attempt_token"),
                    }
                )
            for other_id, other in active.items():
                if other_id == reservation_id:
                    continue
                other_episodes = {
                    str(item).strip()
                    for item in (other.get("episode_ids") or [])
                    if str(item).strip()
                }
                other_candidates = {
                    str(item).strip()
                    for item in (other.get("candidate_keys") or [])
                    if str(item).strip()
                }
                other_descriptors = [
                    descriptor
                    for raw_descriptor in (other.get("episode_descriptors") or [])
                    if (
                        descriptor := _normalized_coach_episode_descriptor(
                            raw_descriptor
                        )
                    )
                    is not None
                ]
                descriptors_overlap = any(
                    _coach_episode_descriptors_are_contiguous(requested, existing)
                    for requested in normalized_episode_descriptors
                    for existing in other_descriptors
                )
                if not (
                    requested_episodes.intersection(other_episodes)
                    or requested_candidates.intersection(other_candidates)
                    or descriptors_overlap
                ):
                    continue
                try:
                    other_priority = int(other.get("priority") or 0)
                except (TypeError, ValueError, OverflowError):
                    other_priority = 0
                if other_priority >= normalized_priority:
                    return {
                        **requested_payload,
                        "reserved": False,
                        "idempotent": False,
                        "reason": "realtime_provider_episode_reserved",
                        "conflict": {
                            "reservation_id": other_id,
                            "job_id": str(other.get("job_id") or ""),
                            "priority": other_priority,
                            "expires_at_ms": other.get("expires_at_ms"),
                        },
                    }
                superseded.append(
                    {
                        "reservation_id": other_id,
                        "job_id": str(other.get("job_id") or ""),
                        "priority": other_priority,
                        "attempt_generation": other.get("attempt_generation"),
                        "attempt_token": other.get("attempt_token"),
                    }
                )

            # A stronger candidate may upgrade the episode. Finish lower
            # priority reservations in this same transaction before publishing
            # the new reservation event.
            for other in superseded:
                old_id = str(other["reservation_id"])
                finish_reason = f"superseded_by:{reservation_id}"
                finish_key_digest = hashlib.sha256(
                    "\x1f".join(
                        (
                            old_id,
                            finish_reason,
                            str(other.get("attempt_generation") or ""),
                            str(other.get("attempt_token") or ""),
                        )
                    ).encode("utf-8")
                ).hexdigest()[:24]
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
                    aggregate_type="realtime_provider_reservation",
                    aggregate_id=old_id,
                    occurred_at_ms=normalized_reserved_at_ms,
                    idempotency_key=f"realtime_provider.reservation_finished:{old_id}:{finish_key_digest}",
                    payload={
                        "reservation_id": old_id,
                        "job_id": str(other["job_id"]),
                        "status": "superseded",
                        "reason": finish_reason,
                        "superseded_by": reservation_id,
                        "finished_at_ms": normalized_reserved_at_ms,
                        **(
                            {"attempt_generation": other["attempt_generation"]}
                            if other.get("attempt_generation") is not None
                            else {}
                        ),
                        **(
                            {"attempt_token": other["attempt_token"]}
                            if other.get("attempt_token")
                            else {}
                        ),
                    },
                    correlation_id=job_id,
                    causation_id=reservation_id,
                )

            payload_digest = hashlib.sha256(_json_dump(requested_payload).encode("utf-8")).hexdigest()[:24]
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type=REALTIME_PROVIDER_RESERVATION_EVENT_TYPE,
                aggregate_type="realtime_provider_reservation",
                aggregate_id=reservation_id,
                occurred_at_ms=normalized_reserved_at_ms,
                idempotency_key=f"realtime_provider.reservation:{reservation_id}:{payload_digest}",
                payload=requested_payload,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
        return {
            **requested_payload,
            "reserved": True,
            "idempotent": False,
            "conflict": None,
        }

    def finish_realtime_provider_attempt(
        self,
        *,
        meeting_id: str,
        reservation_id: str,
        status: str,
        reason: str | None = None,
        attempt_token: str | None = None,
        attempt_generation: int | None = None,
        finished_at_ms: int,
    ) -> dict[str, Any]:
        """Commit or release a prior reservation exactly once.

        ``attempt_token`` is the compare-and-swap fence returned by
        :meth:`reserve_realtime_provider_attempt`. It is optional only for
        backwards compatibility with pre-fence callers; new callers must pass
        it so a late completion cannot finish a newer TTL-reused reservation.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        reservation_id = _required(reservation_id, "reservation_id")
        normalized_status = _required(status, "status").strip().lower()
        if normalized_status not in {"committed", "released", "superseded", "expired"}:
            raise ValueError("reservation finish status is invalid")
        normalized_reason = str(reason or "").strip()[:256]
        normalized_attempt_token = _normalized_realtime_provider_attempt_token(attempt_token)
        normalized_attempt_generation = _normalized_realtime_provider_attempt_generation(
            attempt_generation
        )
        if attempt_generation is not None and normalized_attempt_generation is None:
            raise ValueError("attempt_generation must be a positive integer")
        normalized_finished_at_ms = max(0, int(finished_at_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            states = self._realtime_provider_reservation_states_locked(meeting_id)
            current = states.get(reservation_id)
            if current is None:
                result = {
                    "reservation_id": reservation_id,
                    "status": "unknown",
                    "finished": False,
                    "idempotent": True,
                }
                if normalized_attempt_token is not None:
                    result.update(
                        {
                            "stale": True,
                            "ignored": True,
                            "reason": "reservation_attempt_unknown",
                        }
                    )
                return result
            try:
                current_token = _normalized_realtime_provider_attempt_token(
                    current.get("attempt_token")
                )
            except ValueError:
                current_token = None
            current_generation = _normalized_realtime_provider_attempt_generation(
                current.get("attempt_generation")
            )
            if (
                normalized_attempt_token is None
                and normalized_attempt_generation is None
                and current_token is not None
                and current_generation is not None
                and current_generation > 1
            ):
                # Once an id has been reused, a legacy tokenless completion is
                # inherently ambiguous. Reject it rather than allowing an old
                # worker to close the newer lifecycle. Generation one remains
                # compatible with callers written before the fence existed.
                return {
                    **dict(current),
                    "finished": False,
                    "idempotent": True,
                    "stale": True,
                    "ignored": True,
                    "reason": "reservation_attempt_token_required",
                }
            if normalized_attempt_token is not None and normalized_attempt_token != current_token:
                return {
                    **dict(current),
                    "finished": False,
                    "idempotent": True,
                    "stale": True,
                    "ignored": True,
                    "reason": "reservation_attempt_mismatch",
                }
            if (
                normalized_attempt_generation is not None
                and current_generation is not None
                and normalized_attempt_generation != current_generation
            ):
                return {
                    **dict(current),
                    "finished": False,
                    "idempotent": True,
                    "stale": True,
                    "ignored": True,
                    "reason": "reservation_attempt_mismatch",
                }
            if str(current.get("status") or "") != "reserved":
                return {
                    **dict(current),
                    "finished": True,
                    "idempotent": True,
                }
            payload = {
                "reservation_id": reservation_id,
                "job_id": str(current.get("job_id") or ""),
                "status": normalized_status,
                "reason": normalized_reason,
                "finished_at_ms": normalized_finished_at_ms,
            }
            if current_generation is not None:
                payload["attempt_generation"] = current_generation
            if current_token is not None:
                payload["attempt_token"] = current_token
            finish_digest = hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()[:24]
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type=REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
                aggregate_type="realtime_provider_reservation",
                aggregate_id=reservation_id,
                occurred_at_ms=normalized_finished_at_ms,
                idempotency_key=f"realtime_provider.reservation_finished:{reservation_id}:{finish_digest}",
                payload=payload,
                correlation_id=meeting_id,
                causation_id=reservation_id,
            )
        return {
            **dict(current),
            **payload,
            "finished": True,
            "idempotent": False,
        }

    def _next_event_seq_locked(self, meeting_id: str) -> int:
        return int(
            self._conn.execute(
                "SELECT MAX("
                "COALESCE((SELECT latest_seq FROM meetings WHERE id = ?), 0), "
                "COALESCE(MAX(seq), 0)"
                ") + 1 FROM meeting_events WHERE meeting_id = ?",
                (meeting_id, meeting_id),
            ).fetchone()[0]
        )

    def _append_governance_audit_locked(
        self,
        *,
        event_type: str,
        requested_by: str,
        occurred_at_ms: int,
        idempotency_key: str,
        payload: Mapping[str, Any],
        meeting_id: str | None = None,
        deletion_job_id: str | None = None,
        deletion_scope: str | None = None,
        retention_policy: str | None = None,
    ) -> None:
        audit_id = _stable_id("audit", idempotency_key)
        self._conn.execute(
            "INSERT OR IGNORE INTO data_governance_audit_events ("
            "id, event_type, meeting_id, deletion_job_id, deletion_scope, requested_by, "
            "retention_policy, occurred_at_ms, idempotency_key, payload_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                audit_id,
                _required(event_type, "event_type"),
                meeting_id,
                deletion_job_id,
                deletion_scope,
                requested_by,
                retention_policy,
                max(0, int(occurred_at_ms)),
                _required(idempotency_key, "idempotency_key"),
                _json_dump(dict(payload)),
            ),
        )

    def _raise_if_tombstoned_locked(self, meeting_id: str) -> None:
        if (
            self._conn.execute(
                "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            is not None
        ):
            raise MeetingDeletedError(f"meeting was deleted: {meeting_id}")

    def _append_event_locked(
        self,
        *,
        meeting_id: str,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        occurred_at_ms: int,
        idempotency_key: str,
        payload: Mapping[str, Any],
        correlation_id: str | None = None,
        causation_id: str | None = None,
    ) -> int:
        event_seq = self._next_event_seq_locked(meeting_id)
        event_id = _stable_id("evt", meeting_id, idempotency_key)
        self._conn.execute(
            "INSERT INTO meeting_events ("
            "meeting_id, seq, event_id, type, aggregate_type, aggregate_id, "
            "occurred_at_ms, correlation_id, causation_id, idempotency_key, payload_json"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                meeting_id,
                event_seq,
                event_id,
                event_type,
                aggregate_type,
                aggregate_id,
                occurred_at_ms,
                correlation_id,
                causation_id,
                idempotency_key,
                _json_dump(payload),
            ),
        )
        self._conn.execute(
            "UPDATE meetings SET latest_seq = ?, revision = revision + 1, updated_at_ms = ? WHERE id = ?",
            (event_seq, occurred_at_ms, meeting_id),
        )
        return event_seq

    def _meeting_state_locked(self, meeting_id: str) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? ORDER BY kind, updated_at_ms, entity_id",
            (meeting_id,),
        ).fetchall()
        topic = None
        questions: list[dict[str, Any]] = []
        decisions: list[dict[str, Any]] = []
        actions: list[dict[str, Any]] = []
        risks: list[dict[str, Any]] = []
        for row in rows:
            entity = self._entity_dict(row)
            if row["kind"] == "current_topic":
                topic = entity
            elif row["kind"] == "open_question":
                questions.append(entity)
            elif row["kind"] == "decision_candidate":
                decisions.append(entity)
            elif row["kind"] == "action_item":
                actions.append(entity)
            elif row["kind"] == "risk":
                risks.append(entity)
        return {
            "current_topic": topic,
            "open_questions": questions[-3:],
            "decision_candidates": decisions,
            "action_items": actions,
            "risks": risks,
        }

    def _update_meeting_state_locked(
        self,
        *,
        meeting_id: str,
        segments: list[Mapping[str, Any]],
        now_ms: int,
        causation_id: str,
    ) -> None:
        if self.semantic_projection_mode == "llm_first":
            # Raw ASR is the source of truth. Formal meeting semantics are
            # committed only through apply_intelligence_response(), after the
            # structured LLM evidence barrier has accepted the response.
            return
        projected = extract_meeting_state(
            segments,
            previous_state=self._meeting_state_locked(meeting_id),
        )
        current_transcript_seq = max(
            (int(segment.get("transcript_seq") or 0) for segment in segments),
            default=0,
        )
        if current_transcript_seq <= 0:
            raise ValueError("meeting state update requires a positive transcript_seq")
        topic = projected.get("current_topic")
        if isinstance(topic, Mapping):
            stored_topic = self._upsert_entity_locked(
                meeting_id,
                "current_topic",
                topic,
                current_transcript_seq=current_transcript_seq,
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.topic.updated",
                aggregate_type="meeting_entity",
                aggregate_id=str(topic["id"]),
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.topic:{causation_id}:{topic['id']}",
                payload={"topic": stored_topic},
                correlation_id=meeting_id,
                causation_id=causation_id,
            )

        projected_questions = [
            question for question in projected.get("open_questions") or [] if isinstance(question, Mapping)
        ]
        for question in projected_questions:
            if not isinstance(question, Mapping):
                continue
            stored_question = self._upsert_entity_locked(
                meeting_id,
                "open_question",
                question,
                current_transcript_seq=current_transcript_seq,
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.open_question.updated",
                aggregate_type="meeting_entity",
                aggregate_id=str(question["id"]),
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.question:{causation_id}:{question['id']}",
                payload={"question": stored_question},
                correlation_id=meeting_id,
                causation_id=causation_id,
            )

        for kind, facts, event_type in (
            ("decision_candidate", projected.get("decision_candidates") or [], "meeting.decision.updated"),
            ("action_item", projected.get("action_items") or [], "meeting.action_item.updated"),
            ("risk", projected.get("risks") or [], "meeting.risk.updated"),
        ):
            for fact in facts:
                if not isinstance(fact, Mapping):
                    continue
                stored_fact = self._upsert_entity_locked(
                    meeting_id,
                    kind,
                    fact,
                    current_transcript_seq=current_transcript_seq,
                )
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=event_type,
                    aggregate_type="meeting_entity",
                    aggregate_id=str(fact["id"]),
                    occurred_at_ms=now_ms,
                    idempotency_key=f"meeting.{kind}:{causation_id}:{fact['id']}",
                    payload={"entity": stored_fact, "kind": kind},
                    correlation_id=meeting_id,
                    causation_id=causation_id,
                )

    def _upsert_entity_locked(
        self,
        meeting_id: str,
        kind: str,
        entity: Mapping[str, Any],
        *,
        current_transcript_seq: int,
    ) -> dict[str, Any]:
        entity_id = str(entity["id"])
        status = str(entity.get("status") or "unknown")
        text = str(entity["text"])
        confidence = float(entity.get("confidence") or 0.0)
        evidence = entity.get("evidence") if isinstance(entity.get("evidence"), Mapping) else {}
        evidence_items = entity.get("evidence_items")
        if not isinstance(evidence_items, list):
            evidence_items = [evidence] if evidence else []
        updated_at_ms = entity.get("updated_at_ms")
        existing = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, entity_id),
        ).fetchone()
        evidence_segment_ids = list(entity.get("evidence_segment_ids") or [])
        if existing is not None:
            evidence_segment_ids = list(
                dict.fromkeys(
                    [
                        *json.loads(existing["evidence_segment_ids_json"]),
                        *evidence_segment_ids,
                    ]
                )
            )
            old_evidence = json.loads(existing["evidence_json"] or "{}")
            old_evidence_items = [old_evidence] if old_evidence else []
            if isinstance(evidence_items, list):
                evidence_items = [*old_evidence_items, *evidence_items]
            if existing["status"] in {"confirmed", "dismissed"}:
                status = str(existing["status"])
        evidence_items = list(dict.fromkeys(_json_dump(item) for item in evidence_items))
        evidence_items_value = [json.loads(item) for item in evidence_items]
        if evidence_items_value:
            evidence = evidence_items_value[-1]
        evidence_json = _json_dump(evidence_segment_ids)
        structured_evidence_json = _json_dump(evidence)
        owner = entity.get("owner")
        deadline = entity.get("deadline")
        mitigation = entity.get("mitigation")
        if existing is not None:
            owner = owner if owner is not None else existing["owner"]
            deadline = deadline if deadline is not None else existing["deadline"]
            mitigation = mitigation if mitigation is not None else existing["mitigation"]
        changed = existing is None or any(
            existing[field] != value
            for field, value in (
                ("kind", kind),
                ("status", status),
                ("text", text),
                ("confidence", confidence),
                ("evidence_json", structured_evidence_json),
                ("evidence_segment_ids_json", evidence_json),
                ("owner", owner),
                ("deadline", deadline),
                ("mitigation", mitigation),
                ("updated_at_ms", updated_at_ms),
            )
        )
        version = 1 if existing is None else int(existing["version"]) + int(changed)
        first_seen_seq = current_transcript_seq if existing is None else int(existing["first_seen_seq"])
        last_updated_seq = current_transcript_seq if existing is None or changed else int(existing["last_updated_seq"])
        self._conn.execute(
            "INSERT INTO meeting_entities ("
            "meeting_id, entity_id, kind, status, text, confidence, evidence_json, "
            "evidence_segment_ids_json, owner, deadline, mitigation, updated_at_ms, "
            "version, first_seen_seq, last_updated_seq"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(meeting_id, entity_id) DO UPDATE SET "
            "kind = excluded.kind, status = excluded.status, text = excluded.text, "
            "confidence = excluded.confidence, evidence_json = excluded.evidence_json, "
            "evidence_segment_ids_json = excluded.evidence_segment_ids_json, "
            "owner = excluded.owner, deadline = excluded.deadline, mitigation = excluded.mitigation, "
            "updated_at_ms = excluded.updated_at_ms, version = excluded.version, "
            "first_seen_seq = excluded.first_seen_seq, last_updated_seq = excluded.last_updated_seq",
            (
                meeting_id,
                entity_id,
                kind,
                status,
                text,
                confidence,
                structured_evidence_json,
                evidence_json,
                owner,
                deadline,
                mitigation,
                updated_at_ms,
                version,
                first_seen_seq,
                last_updated_seq,
            ),
        )
        if existing is not None and changed:
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "meeting_entity", entity_id,
                                     max(0, int(updated_at_ms)) if updated_at_ms is not None else int(time.time() * 1000),
                                     source_meeting_id=meeting_id)
        row = self._conn.execute(
            "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
            (meeting_id, entity_id),
        ).fetchone()
        return self._entity_dict(row)

    def create_user_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        kind: str,
        text: str,
        evidence: Any,
        now_ms: int,
        source_evidence: Sequence[Mapping[str, Any]] | None = None,
        source_message_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        entity_id = _required(entity_id, "entity_id")
        normalized_kind = str(kind or "").strip()
        event_types = {
            "decision_candidate": "meeting.decision.updated",
            "action_item": "meeting.action_item.updated",
            "risk": "meeting.risk.updated",
            "open_question": "meeting.open_question.updated",
        }
        if normalized_kind not in event_types:
            raise ValueError("unsupported meeting entity kind")
        normalized_text = " ".join(str(text or "").split())
        if not normalized_text or len(normalized_text) > 4_000:
            raise ValueError("entity text must contain 1 to 4000 characters")
        if evidence is None:
            evidence = []
        if not isinstance(evidence, list) or len(evidence) > 64:
            raise ValueError("entity evidence must contain at most 64 items")
        normalized_evidence: list[dict[str, Any]] = []
        for index, item in enumerate(evidence):
            if not isinstance(item, Mapping):
                raise ValueError(f"evidence[{index}] must be an object")
            segment_id = _required(str(item.get("segment_id") or ""), f"evidence[{index}].segment_id")
            quote = _required(str(item.get("quote") or ""), f"evidence[{index}].quote")
            normalized_evidence.append(
                {
                    "segment_id": segment_id,
                    "transcript_seq": item.get("transcript_seq"),
                    "start_ms": item.get("start_ms"),
                    "end_ms": item.get("end_ms"),
                    "quote": quote[:4_000],
                }
            )
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            existing = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            if existing is not None:
                return self._entity_dict(existing)
            current_transcript_seq = int(
                self._conn.execute(
                    "SELECT COALESCE(MAX(transcript_seq), 0) FROM transcript_segments WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()[0]
            )
            document_sources = list(source_evidence or [])
            verified_source_message_id = None
            if source_message_id:
                source_message = self._conn.execute(
                    "SELECT * FROM ask_messages WHERE message_id=? AND meeting_id=? AND role='assistant' AND status='completed'",
                    (source_message_id, meeting_id),
                ).fetchone()
                if source_message is not None:
                    verified_source_message_id = source_message["message_id"]
                    document_sources = [item for item in json.loads(source_message["evidence_json"] or "[]") if item.get("source_type") in {"document", "meeting_attachment"}]
            if len(document_sources) > 6 or any(not isinstance(item, Mapping) or item.get("source_type") not in {"document", "meeting_attachment"} for item in document_sources):
                raise ValueError("entity sources must contain at most 6 typed document references")
            if document_sources and source_evidence_state(self._conn, meeting_id, document_sources) != "valid":
                raise ValueError("资料来源已经变化，请重新核对后保存")
            stored_evidence = ({"source_evidence": document_sources, "transcript_evidence": normalized_evidence,
                                "source_message_id": verified_source_message_id}
                               if document_sources else normalized_evidence[-1] if normalized_evidence else {})
            entity = self._upsert_entity_locked(
                meeting_id,
                normalized_kind,
                {
                    "id": entity_id,
                    "status": "candidate" if normalized_kind != "open_question" else "open",
                    "text": normalized_text,
                    "confidence": 1.0,
                    "evidence_segment_ids": [item["segment_id"] for item in normalized_evidence],
                    "evidence": stored_evidence,
                    "evidence_items": [stored_evidence] if document_sources else normalized_evidence,
                    "owner": None,
                    "deadline": None,
                    "mitigation": None,
                    "updated_at_ms": now_ms,
                },
                current_transcript_seq=current_transcript_seq,
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type=event_types[normalized_kind],
                aggregate_type="meeting_entity",
                aggregate_id=entity_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.entity.user_create:{entity_id}",
                payload={"entity": entity, "operation": "user_create", "source": "user"},
                correlation_id=meeting_id,
                causation_id=entity_id,
            )
            row = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
        return self._entity_dict(row)

    def set_entity_status(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        status: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a human confirmation or dismissal without changing evidence."""

        meeting_id = _required(meeting_id, "meeting_id")
        entity_id = _required(entity_id, "entity_id")
        status = _required(status, "status")
        if status not in {"candidate", "confirmed", "dismissed"}:
            raise ValueError("entity status must be candidate, confirmed, or dismissed")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"meeting entity not found: {entity_id}")
            if str(row["status"]) == status:
                return self._entity_dict(row)
            self._conn.execute(
                "UPDATE meeting_entities SET status = ?, version = version + 1, updated_at_ms = ? "
                "WHERE meeting_id = ? AND entity_id = ?",
                (status, now_ms, meeting_id, entity_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            event_type = {
                "current_topic": "meeting.topic.updated",
                "open_question": "meeting.open_question.updated",
                "decision_candidate": "meeting.decision.updated",
                "action_item": "meeting.action_item.updated",
                "risk": "meeting.risk.updated",
            }[str(updated["kind"])]
            entity = self._entity_dict(updated)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type=event_type,
                aggregate_type="meeting_entity",
                aggregate_id=entity_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.entity.status:{entity_id}:{int(updated['version'])}",
                payload={"entity": entity, "status": status},
                correlation_id=correlation_id or meeting_id,
                causation_id=entity_id,
            )
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "meeting_entity", entity_id, now_ms, source_meeting_id=meeting_id)
            return entity

    def update_entity_fields(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        fields: Mapping[str, Any],
        expected_version: int | None,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        entity_id = _required(entity_id, "entity_id")
        allowed_fields = {"text", "owner", "deadline", "mitigation"}
        unsupported = set(fields) - allowed_fields
        if unsupported:
            raise ValueError(f"unsupported entity fields: {', '.join(sorted(unsupported))}")
        if not fields:
            raise ValueError("entity update requires at least one editable field")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"meeting entity not found: {entity_id}")
            if expected_version is not None and int(row["version"]) != int(expected_version):
                raise RuntimeError("meeting entity version conflict")
            values = {
                "text": str(row["text"]),
                "owner": row["owner"],
                "deadline": row["deadline"],
                "mitigation": row["mitigation"],
            }
            for field in allowed_fields.intersection(fields):
                value = fields[field]
                if field == "text":
                    normalized = " ".join(str(value or "").split())
                    if not normalized or len(normalized) > 4_000:
                        raise ValueError("entity text must contain 1 to 4000 characters")
                    values[field] = normalized
                else:
                    normalized = " ".join(str(value or "").split()) or None
                    if normalized is not None and len(normalized) > 500:
                        raise ValueError(f"entity {field} must not exceed 500 characters")
                    values[field] = normalized
            changed = any(values[field] != row[field] for field in allowed_fields)
            if not changed:
                return self._entity_dict(row)
            self._conn.execute(
                "UPDATE meeting_entities SET text = ?, owner = ?, deadline = ?, mitigation = ?, "
                "version = version + 1, updated_at_ms = ? WHERE meeting_id = ? AND entity_id = ?",
                (
                    values["text"],
                    values["owner"],
                    values["deadline"],
                    values["mitigation"],
                    now_ms,
                    meeting_id,
                    entity_id,
                ),
            )
            updated = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            entity = self._entity_dict(updated)
            event_type = {
                "current_topic": "meeting.topic.updated",
                "open_question": "meeting.open_question.updated",
                "decision_candidate": "meeting.decision.updated",
                "action_item": "meeting.action_item.updated",
                "risk": "meeting.risk.updated",
            }[str(updated["kind"])]
            event_seq = self._append_event_locked(
                meeting_id=meeting_id,
                event_type=event_type,
                aggregate_type="meeting_entity",
                aggregate_id=entity_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.entity.user_edit:{entity_id}:{int(updated['version'])}",
                payload={"entity": entity, "operation": "user_edit", "source": "user"},
                correlation_id=correlation_id or meeting_id,
                causation_id=entity_id,
            )
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "meeting_entity", entity_id, now_ms, source_meeting_id=meeting_id)
            self._conn.execute(
                "UPDATE meeting_entities SET last_updated_seq = ? WHERE meeting_id = ? AND entity_id = ?",
                (event_seq, meeting_id, entity_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, entity_id),
            ).fetchone()
            return self._entity_dict(updated)

    def merge_entities(
        self,
        *,
        meeting_id: str,
        target_entity_id: str,
        source_entity_id: str,
        expected_target_version: int | None,
        expected_source_version: int | None,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        target_entity_id = _required(target_entity_id, "target_entity_id")
        source_entity_id = _required(source_entity_id, "source_entity_id")
        if target_entity_id == source_entity_id:
            raise ValueError("an entity cannot be merged into itself")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            target = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, target_entity_id),
            ).fetchone()
            source = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, source_entity_id),
            ).fetchone()
            if target is None or source is None:
                raise KeyError("meeting entity merge target or source was not found")
            if str(target["kind"]) != str(source["kind"]):
                raise ValueError("only entities of the same kind can be merged")
            if expected_target_version is not None and int(target["version"]) != int(expected_target_version):
                raise RuntimeError("meeting entity target version conflict")
            if expected_source_version is not None and int(source["version"]) != int(expected_source_version):
                raise RuntimeError("meeting entity source version conflict")
            evidence_ids = list(
                dict.fromkeys(
                    [
                        *json.loads(target["evidence_segment_ids_json"]),
                        *json.loads(source["evidence_segment_ids_json"]),
                    ]
                )
            )
            self._conn.execute(
                "UPDATE meeting_entities SET evidence_segment_ids_json = ?, version = version + 1, "
                "updated_at_ms = ? WHERE meeting_id = ? AND entity_id = ?",
                (_json_dump(evidence_ids), now_ms, meeting_id, target_entity_id),
            )
            self._conn.execute(
                "UPDATE meeting_entities SET status = 'dismissed', version = version + 1, "
                "updated_at_ms = ? WHERE meeting_id = ? AND entity_id = ?",
                (now_ms, meeting_id, source_entity_id),
            )
            merged_target = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, target_entity_id),
            ).fetchone()
            merged_source = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, source_entity_id),
            ).fetchone()
            event_seq = self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.entity.merged",
                aggregate_type="meeting_entity",
                aggregate_id=target_entity_id,
                occurred_at_ms=now_ms,
                idempotency_key=(
                    f"meeting.entity.merge:{target_entity_id}:{source_entity_id}:"
                    f"{int(merged_target['version'])}:{int(merged_source['version'])}"
                ),
                payload={
                    "target": self._entity_dict(merged_target),
                    "source": self._entity_dict(merged_source),
                    "operation": "user_merge",
                    "source_entity_id": source_entity_id,
                    "source_type": "user",
                },
                correlation_id=correlation_id or meeting_id,
                causation_id=source_entity_id,
            )
            self._conn.execute(
                "UPDATE meeting_entities SET last_updated_seq = ? WHERE meeting_id = ? AND entity_id IN (?, ?)",
                (event_seq, meeting_id, target_entity_id, source_entity_id),
            )
            target_result = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, target_entity_id),
            ).fetchone()
            source_result = self._conn.execute(
                "SELECT * FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                (meeting_id, source_entity_id),
            ).fetchone()
            return {
                "target": self._entity_dict(target_result),
                "source": self._entity_dict(source_result),
            }

    def confirm_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.set_entity_status(
            meeting_id=meeting_id,
            entity_id=entity_id,
            status="confirmed",
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def dismiss_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.set_entity_status(
            meeting_id=meeting_id,
            entity_id=entity_id,
            status="dismissed",
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def ignore_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.dismiss_entity(
            meeting_id=meeting_id,
            entity_id=entity_id,
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def confirm_meeting_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.confirm_entity(
            meeting_id=meeting_id,
            entity_id=entity_id,
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def dismiss_meeting_entity(
        self,
        *,
        meeting_id: str,
        entity_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        return self.dismiss_entity(
            meeting_id=meeting_id,
            entity_id=entity_id,
            now_ms=now_ms,
            correlation_id=correlation_id,
        )

    def create_meeting(
        self,
        *,
        meeting_id: str,
        title: str | None,
        now_ms: int,
        title_source: str | None = None,
        material_set_id: str | None = None,
        expected_material_set_revision: int | None = None,
        idempotency_key: str | None = None,
        creation_fingerprint: str | None = None,
        storage_preflight: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        normalized_title = _validated_title(title) if str(title or "").strip() else fallback_meeting_title(now_ms)
        normalized_source = _validated_title_source(
            title_source or ("user" if str(title or "").strip() else "fallback")
        )
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if idempotency_key:
                receipt = self.get_meeting_creation_receipt(idempotency_key, creation_fingerprint or "")
                if receipt is not None:
                    return {**receipt["meeting"], "material_set": receipt.get("material_set"), "creation_replayed": True}
            result = self._conn.execute(
                "INSERT OR IGNORE INTO meetings ("
                "id, state, title, title_source, started_at_ms, latest_seq, revision, "
                "created_at_ms, updated_at_ms"
                ") VALUES (?, 'live', ?, ?, ?, 0, 1, ?, ?)",
                (meeting_id, normalized_title, normalized_source, now_ms, now_ms, now_ms),
            )
            if result.rowcount == 1:
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="meeting.started",
                    aggregate_type="meeting",
                    aggregate_id=meeting_id,
                    occurred_at_ms=now_ms,
                    idempotency_key="meeting.started",
                    payload={
                        "meeting_id": meeting_id,
                        "state": "live",
                        "title": normalized_title,
                        "title_source": normalized_source,
                        "started_at_ms": now_ms,
                    },
                    correlation_id=meeting_id,
                )
            row = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            meeting = self._meeting_dict(row)
            material_set = None
            if material_set_id is not None:
                from .meeting_materials import bind_material_set
                material_set = bind_material_set(self._conn, material_set_id, meeting_id,
                                                expected_revision=expected_material_set_revision, now_ms=now_ms)
            if idempotency_key:
                self._append_event_locked(meeting_id=meeting_id, event_type="meeting.creation.accepted", aggregate_type="meeting",
                                          aggregate_id=meeting_id, occurred_at_ms=now_ms, idempotency_key=idempotency_key,
                                          payload={"request_fingerprint": creation_fingerprint, "meeting": meeting,
                                                   "material_set": material_set, "storage_preflight": dict(storage_preflight or {})}, correlation_id=meeting_id)
            return {**meeting, **({"material_set": material_set} if material_set is not None else {})}

    def get_meeting_creation_receipt(self, idempotency_key: str, fingerprint: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT meeting_id,payload_json FROM meeting_events WHERE type='meeting.creation.accepted' AND idempotency_key=? LIMIT 1", (idempotency_key,)).fetchone()
            if row is None:
                return None
            payload = json.loads(row["payload_json"] or "{}")
            if payload.get("request_fingerprint") != fingerprint:
                raise RuntimeError("meeting creation idempotency conflict")
            self._raise_if_tombstoned_locked(row["meeting_id"])
            if self._conn.execute("SELECT 1 FROM meetings WHERE id=?", (row["meeting_id"],)).fetchone() is None:
                raise KeyError("meeting creation result is unavailable")
            return payload

    def update_meeting_title(
        self,
        *,
        meeting_id: str,
        title: str,
        title_source: str,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_title = _validated_title(title)
        normalized_source = _validated_title_source(title_source)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            if row is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            if normalized_source == "ai" and row["title_source"] == "user":
                return {**self._meeting_dict(row), "updated": False}
            if row["title"] == normalized_title and row["title_source"] == normalized_source:
                return {**self._meeting_dict(row), "updated": False}
            self._conn.execute(
                "UPDATE meetings SET title = ?, title_source = ?, updated_at_ms = ? WHERE id = ?",
                (normalized_title, normalized_source, now_ms, meeting_id),
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.title.updated",
                aggregate_type="meeting",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.title:{int(row['revision']) + 1}:{hashlib.sha256(normalized_title.encode()).hexdigest()[:12]}",
                payload={"title": normalized_title, "title_source": normalized_source},
                correlation_id=meeting_id,
            )
            updated = self._conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        return {**self._meeting_dict(updated), "updated": True}

    def get_meeting(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"meeting not found: {meeting_id}")
        return self._meeting_dict(row)

    def finalize_migration_only_meeting(
        self,
        *,
        meeting_id: str,
        source_checksum: str,
        now_ms: int,
    ) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        source_checksum = _required(source_checksum, "source_checksum")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            meeting = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            if meeting is None:
                return False
            final_events = self._conn.execute(
                "SELECT causation_id FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'transcript.segment.finalized'",
                (meeting_id,),
            ).fetchall()
            if not final_events or any(
                not str(row["causation_id"] or "").startswith("migration:") for row in final_events
            ):
                return False
            self._conn.execute(
                "UPDATE meetings SET state = 'ended', "
                "started_at_ms = CASE WHEN COALESCE(started_at_ms, 0) < 1000000000000 "
                "THEN ? ELSE started_at_ms END, "
                "ended_at_ms = CASE WHEN COALESCE(ended_at_ms, 0) < 1000000000000 "
                "THEN ? ELSE ended_at_ms END, "
                "created_at_ms = CASE WHEN created_at_ms < 1000000000000 "
                "THEN ? ELSE created_at_ms END, "
                "revision = revision + 1, "
                "updated_at_ms = CASE WHEN updated_at_ms < 1000000000000 "
                "THEN ? ELSE MAX(updated_at_ms, ?) END WHERE id = ? AND ("
                "state != 'ended' OR COALESCE(started_at_ms, 0) < 1000000000000 OR "
                "COALESCE(ended_at_ms, 0) < 1000000000000 OR "
                "created_at_ms < 1000000000000 OR updated_at_ms < 1000000000000)",
                (now_ms, now_ms, now_ms, now_ms, now_ms, meeting_id),
            )
            idempotency_key = f"meeting.migration.completed:{source_checksum}"
            existing = self._conn.execute(
                "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                (meeting_id, idempotency_key),
            ).fetchone()
            if existing is None:
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="meeting.migration.completed",
                    aggregate_type="meeting",
                    aggregate_id=meeting_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=idempotency_key,
                    payload={"meeting_id": meeting_id, "state": "ended"},
                    correlation_id=f"migration:{source_checksum}",
                )
        return True

    def reconcile_migrated_transcript_correction(
        self,
        *,
        meeting_id: str,
        final_id: str,
        segment_id: str,
        migration_name: str,
        source_checksum: str,
        original_text: str,
        normalized_text: str,
        correction_status: str,
        now_ms: int,
    ) -> bool:
        """Restore canonical revision state for one migration-owned segment.

        Shadow migration intentionally creates no correction jobs because the
        legacy canonical projection has already applied its revisions. Older
        migrations left those rows permanently ``pending`` and discarded the
        pre-revision text. Reconcile only rows proven to belong to this exact
        migration and never overwrite a segment that has a real correction
        job or has drifted from the source canonical text.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        final_id = _required(final_id, "final_id")
        segment_id = _required(segment_id, "segment_id")
        migration_name = _required(migration_name, "migration_name")
        source_checksum = _required(source_checksum, "source_checksum")
        original_text = _required(original_text, "original_text")
        normalized_text = _required(normalized_text, "normalized_text")
        normalized_status = str(correction_status or "").strip().lower()
        if normalized_status not in {"changed", "no_change"}:
            raise ValueError("migration correction status must be changed or no_change")
        updated_at_ms = max(0, int(now_ms))
        with self._write_transaction():
            event = self._conn.execute(
                "SELECT causation_id FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'transcript.segment.finalized' AND idempotency_key = ?",
                (meeting_id, f"transcript.final:{final_id}"),
            ).fetchone()
            segment = self._conn.execute(
                "SELECT normalized_text FROM transcript_segments WHERE meeting_id = ? "
                "AND segment_id = ? AND final_id = ?",
                (meeting_id, segment_id, final_id),
            ).fetchone()
            causation_id = str(event["causation_id"] or "") if event is not None else ""
            event_checksum = causation_id.removeprefix("migration:")
            current_marker = self._conn.execute(
                "SELECT 1 FROM v2_migration_markers WHERE migration_name = ? "
                "AND source_checksum = ? LIMIT 1",
                (migration_name, source_checksum),
            ).fetchone()
            event_marker = self._conn.execute(
                "SELECT 1 FROM v2_migration_markers WHERE migration_name = ? "
                "AND source_checksum = ? LIMIT 1",
                (migration_name, event_checksum),
            ).fetchone()
            has_non_migration_final = self._conn.execute(
                "SELECT 1 FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'transcript.segment.finalized' "
                "AND (causation_id IS NULL OR causation_id NOT LIKE 'migration:%') "
                "LIMIT 1",
                (meeting_id,),
            ).fetchone()
            if (
                event is None
                or not causation_id.startswith("migration:")
                or current_marker is None
                or event_marker is None
                or has_non_migration_final is not None
                or segment is None
                or str(segment["normalized_text"] or "") != normalized_text
            ):
                return False
            has_real_correction_job = self._conn.execute(
                "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
                "AND evidence_segment_id = ? LIMIT 1",
                (meeting_id, segment_id),
            ).fetchone()
            if has_real_correction_job is not None:
                return False
            result = self._conn.execute(
                "UPDATE transcript_segments SET text = ?, normalized_text = ?, "
                "revision = CASE WHEN ? = 'changed' THEN MAX(revision, 2) ELSE revision END, "
                "correction_status = ?, correction_before_text = ?, correction_after_text = ?, "
                "correction_error_class = NULL, correction_updated_at_ms = ?, "
                "updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND segment_id = ? AND final_id = ?",
                (
                    original_text,
                    normalized_text,
                    normalized_status,
                    normalized_status,
                    original_text,
                    normalized_text,
                    updated_at_ms,
                    updated_at_ms,
                    meeting_id,
                    segment_id,
                    final_id,
                ),
            )
        return result.rowcount == 1

    def _ensure_meeting_speaker_locked(
        self,
        *,
        meeting_id: str,
        speaker_id: str,
        now_ms: int,
    ) -> sqlite3.Row:
        existing = self._conn.execute(
            "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
            (meeting_id, speaker_id),
        ).fetchone()
        if existing is not None:
            return existing
        ordinal = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM meeting_speakers WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()[0]
        )
        self._conn.execute(
            "INSERT INTO meeting_speakers ("
            "meeting_id, speaker_id, speaker_label, label_source, label_locked, ordinal, "
            "created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, 'auto', 0, ?, ?, ?)",
            (meeting_id, speaker_id, f"Speaker {ordinal}", ordinal, now_ms, now_ms),
        )
        row = self._conn.execute(
            "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
            (meeting_id, speaker_id),
        ).fetchone()
        if row is None:
            raise RuntimeError("speaker mapping insert did not produce a durable row")
        return row

    def create_or_update_speaker_run(
        self,
        *,
        meeting_id: str,
        run_id: str,
        source: str,
        model: str,
        status: str = "running",
        metadata: Mapping[str, Any] | None = None,
        now_ms: int,
        completed_at_ms: int | None = None,
    ) -> dict[str, Any]:
        """Create one diarization run or update its lifecycle state idempotently."""

        meeting_id = _required(meeting_id, "meeting_id")
        run_id = _required(run_id, "run_id")
        source = _required(source, "source")
        model = _required(model, "model")
        status = str(status or "").strip().lower()
        if status not in {"pending", "running", "completed", "failed"}:
            raise ValueError("speaker run status must be pending, running, completed, or failed")
        if metadata is not None and not isinstance(metadata, Mapping):
            raise ValueError("speaker run metadata must be an object")
        metadata_json = _json_dump(dict(metadata or {}))
        now_ms = max(0, int(now_ms))
        normalized_completed_at_ms = (
            max(0, int(completed_at_ms)) if completed_at_ms is not None else now_ms if status == "completed" else None
        )
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            existing = self._conn.execute(
                "SELECT * FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
                (meeting_id, run_id),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    "INSERT INTO speaker_runs ("
                    "meeting_id, run_id, source, model, status, metadata_json, created_at_ms, "
                    "updated_at_ms, completed_at_ms"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        meeting_id,
                        run_id,
                        source,
                        model,
                        status,
                        metadata_json,
                        now_ms,
                        now_ms,
                        normalized_completed_at_ms,
                    ),
                )
            else:
                identity = {
                    "source": source,
                    "model": model,
                    "metadata_json": metadata_json,
                }
                conflicts = {
                    key: (existing[key], value)
                    for key, value in identity.items()
                    if existing[key] != value
                }
                if conflicts:
                    raise ValueError(f"speaker run was retried with conflicting fields: {conflicts}")
                if existing["status"] != status or existing["completed_at_ms"] != normalized_completed_at_ms:
                    self._conn.execute(
                        "UPDATE speaker_runs SET status = ?, completed_at_ms = ?, "
                        "updated_at_ms = MAX(updated_at_ms, ?) WHERE meeting_id = ? AND run_id = ?",
                        (status, normalized_completed_at_ms, now_ms, meeting_id, run_id),
                    )
            row = self._conn.execute(
                "SELECT * FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
                (meeting_id, run_id),
            ).fetchone()
        return self._speaker_run_dict(row)

    def upsert_speaker_run(self, **kwargs: Any) -> dict[str, Any]:
        """Compatibility spelling for callers that use upsert terminology."""

        return self.create_or_update_speaker_run(**kwargs)

    def append_speaker_turn(
        self,
        *,
        meeting_id: str,
        run_id: str,
        turn_id: str,
        start_ms: int,
        end_ms: int,
        cluster_label: str | None = None,
        speaker_id: str | None = None,
        confidence: float | None = None,
        is_stable: bool = True,
        window_ids: list[str] | tuple[str, ...] | None = None,
        now_ms: int,
    ) -> dict[str, Any]:
        """Append one immutable diarization turn, accepting exact replays."""

        meeting_id = _required(meeting_id, "meeting_id")
        run_id = _required(run_id, "run_id")
        turn_id = _required(turn_id, "turn_id")
        start_ms = max(0, int(start_ms))
        end_ms = int(end_ms)
        if end_ms <= start_ms:
            raise ValueError("speaker turn end_ms must be greater than start_ms")
        if not isinstance(is_stable, bool):
            raise ValueError("speaker turn is_stable must be a boolean")
        normalized_cluster_label = (
            " ".join(str(cluster_label).split()) if cluster_label is not None else None
        )
        if normalized_cluster_label == "":
            normalized_cluster_label = None
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        normalized_confidence = _validated_speaker_confidence(
            confidence,
            speaker_id=normalized_speaker_id,
        )
        normalized_window_ids = [
            _required(window_id, "window_id") for window_id in tuple(window_ids or ())
        ]
        window_ids_json = _json_dump(normalized_window_ids)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute(
                "SELECT 1 FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
                (meeting_id, run_id),
            ).fetchone() is None:
                raise KeyError(f"speaker run not found: {meeting_id}/{run_id}")
            if normalized_speaker_id is not None:
                self._ensure_meeting_speaker_locked(
                    meeting_id=meeting_id,
                    speaker_id=normalized_speaker_id,
                    now_ms=now_ms,
                )
            existing = self._conn.execute(
                "SELECT * FROM speaker_turns WHERE meeting_id = ? AND run_id = ? AND turn_id = ?",
                (meeting_id, run_id, turn_id),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    "INSERT INTO speaker_turns ("
                    "meeting_id, run_id, turn_id, start_ms, end_ms, cluster_label, speaker_id, "
                    "confidence, is_stable, window_ids_json, created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        meeting_id,
                        run_id,
                        turn_id,
                        start_ms,
                        end_ms,
                        normalized_cluster_label,
                        normalized_speaker_id,
                        normalized_confidence,
                        int(is_stable),
                        window_ids_json,
                        now_ms,
                        now_ms,
                    ),
                )
            else:
                identity = {
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "cluster_label": normalized_cluster_label,
                    "speaker_id": normalized_speaker_id,
                    "confidence": normalized_confidence,
                    "is_stable": int(is_stable),
                    "window_ids_json": window_ids_json,
                }
                conflicts = {
                    key: (existing[key], value)
                    for key, value in identity.items()
                    if existing[key] != value
                }
                if conflicts:
                    raise ValueError(f"speaker turn was retried with conflicting fields: {conflicts}")
            row = self._conn.execute(
                "SELECT * FROM speaker_turns WHERE meeting_id = ? AND run_id = ? AND turn_id = ?",
                (meeting_id, run_id, turn_id),
            ).fetchone()
        return self._speaker_turn_dict(row)

    def append_turn(self, **kwargs: Any) -> dict[str, Any]:
        """Compatibility spelling for callers that use the shorter turn name."""

        return self.append_speaker_turn(**kwargs)

    def apply_segment_speaker_attribution(
        self,
        *,
        meeting_id: str,
        run_id: str,
        segment_id: str,
        attribution_revision: int,
        speaker_id: str | None,
        confidence: float | None,
        source: str,
        reason: str,
        now_ms: int,
    ) -> dict[str, Any]:
        """Persist an attribution and advance only the segment speaker projection."""

        meeting_id = _required(meeting_id, "meeting_id")
        run_id = _required(run_id, "run_id")
        segment_id = _required(segment_id, "segment_id")
        if isinstance(attribution_revision, bool):
            raise SpeakerAttributionRevisionConflict("speaker attribution is stale: invalid revision")
        try:
            attribution_revision = int(attribution_revision)
        except (TypeError, ValueError) as exc:
            raise SpeakerAttributionRevisionConflict("speaker attribution is stale: invalid revision") from exc
        if attribution_revision <= 0:
            raise SpeakerAttributionRevisionConflict(
                f"speaker attribution is stale: {attribution_revision}"
            )
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        normalized_confidence = _validated_speaker_confidence(
            confidence,
            speaker_id=normalized_speaker_id,
        )
        source = _required(source, "source")
        reason = _required(reason, "reason")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute(
                "SELECT 1 FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
                (meeting_id, run_id),
            ).fetchone() is None:
                raise KeyError(f"speaker run not found: {meeting_id}/{run_id}")
            segment = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (meeting_id, segment_id),
            ).fetchone()
            if segment is None:
                raise KeyError(f"transcript segment not found: {meeting_id}/{segment_id}")
            current_revision = int(segment["speaker_attribution_revision"] or 0)
            if attribution_revision < current_revision:
                raise SpeakerAttributionRevisionConflict(
                    f"speaker attribution is stale: {attribution_revision} < {current_revision}"
                )
            if normalized_speaker_id is not None:
                speaker_row = self._ensure_meeting_speaker_locked(
                    meeting_id=meeting_id,
                    speaker_id=normalized_speaker_id,
                    now_ms=now_ms,
                )
                speaker_label = str(speaker_row["speaker_label"])
            else:
                speaker_label = None
            existing = self._conn.execute(
                "SELECT * FROM speaker_attributions WHERE meeting_id = ? AND segment_id = ? "
                "AND attribution_revision = ?",
                (meeting_id, segment_id, attribution_revision),
            ).fetchone()
            identity = {
                "run_id": run_id,
                "speaker_id": normalized_speaker_id,
                "confidence": normalized_confidence,
                "source": source,
                "reason": reason,
            }
            if existing is not None:
                conflicts = {
                    key: (existing[key], value)
                    for key, value in identity.items()
                    if existing[key] != value
                }
                if conflicts:
                    raise SpeakerAttributionConflict(
                        f"speaker attribution was replayed with conflicting fields: {conflicts}"
                    )
                if attribution_revision == current_revision:
                    return self._speaker_attribution_dict(existing)
            elif attribution_revision == current_revision:
                raise SpeakerAttributionConflict(
                    "current speaker attribution is missing its durable history row"
                )
            if existing is None:
                self._conn.execute(
                    "INSERT INTO speaker_attributions ("
                    "meeting_id, segment_id, attribution_revision, run_id, speaker_id, confidence, "
                    "source, reason, created_at_ms"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        meeting_id,
                        segment_id,
                        attribution_revision,
                        run_id,
                        normalized_speaker_id,
                        normalized_confidence,
                        source,
                        reason,
                        now_ms,
                    ),
                )
            self._conn.execute(
                "UPDATE transcript_segments SET speaker_id = ?, speaker_label = ?, speaker_confidence = ?, "
                "speaker_attribution_revision = ?, speaker_attribution_source = ?, "
                "speaker_attribution_reason = ?, updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND segment_id = ? AND speaker_attribution_revision < ?",
                (
                    normalized_speaker_id,
                    speaker_label,
                    normalized_confidence,
                    attribution_revision,
                    source,
                    reason,
                    now_ms,
                    meeting_id,
                    segment_id,
                    attribution_revision,
                ),
            )
            event_idempotency_key = f"transcript.segment.speaker_revised:{segment_id}:{attribution_revision}"
            event_row = self._conn.execute(
                "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                (meeting_id, event_idempotency_key),
            ).fetchone()
            if event_row is None:
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="transcript.segment.speaker_revised",
                    aggregate_type="transcript_segment",
                    aggregate_id=segment_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=event_idempotency_key,
                    payload={
                        "meeting_id": meeting_id,
                        "segment_id": segment_id,
                        "attribution_revision": attribution_revision,
                        "run_id": run_id,
                        "speaker_id": normalized_speaker_id,
                        "speaker_label": speaker_label,
                        "speaker_confidence": normalized_confidence,
                        "source": source,
                        "reason": reason,
                    },
                    correlation_id=run_id,
                )
            stored = self._conn.execute(
                "SELECT * FROM speaker_attributions WHERE meeting_id = ? AND segment_id = ? "
                "AND attribution_revision = ?",
                (meeting_id, segment_id, attribution_revision),
            ).fetchone()
        return self._speaker_attribution_dict(stored)

    def list_meeting_speakers(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if (
                self._conn.execute(
                    "SELECT 1 FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                is None
            ):
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT * FROM meeting_speakers WHERE meeting_id = ? ORDER BY ordinal",
                (meeting_id,),
            ).fetchall()
        return {
            "meeting_id": meeting_id,
            "speakers": [self._speaker_dict(row) for row in rows],
        }

    def rename_meeting_speaker(
        self,
        *,
        meeting_id: str,
        speaker_id: str,
        speaker_label: str,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        if normalized_speaker_id is None:
            raise ValueError("speaker_id must not be empty")
        normalized_label = _validated_speaker_label(speaker_label)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
                (meeting_id, normalized_speaker_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"speaker not found: {meeting_id}/{normalized_speaker_id}")
            label_owner = self._conn.execute(
                "SELECT speaker_id FROM meeting_speakers WHERE meeting_id = ? "
                "AND speaker_label = ? AND speaker_id != ?",
                (meeting_id, normalized_label, normalized_speaker_id),
            ).fetchone()
            if label_owner is not None:
                raise SpeakerLabelConflict("speaker_label is already used by another speaker in this meeting")
            self._conn.execute(
                "UPDATE meeting_speakers SET speaker_label = ?, label_source = 'user', label_locked = 1, "
                "updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND speaker_id = ?",
                (normalized_label, now_ms, meeting_id, normalized_speaker_id),
            )
            segment_result = self._conn.execute(
                "UPDATE transcript_segments SET speaker_label = ?, updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND speaker_id = ?",
                (normalized_label, now_ms, meeting_id, normalized_speaker_id),
            )
            paragraph_result = self._conn.execute(
                "UPDATE semantic_paragraphs SET speaker_label = ?, updated_at_ms = MAX(updated_at_ms, ?) "
                "WHERE meeting_id = ? AND speaker_id = ?",
                (normalized_label, now_ms, meeting_id, normalized_speaker_id),
            )
            updated = self._conn.execute(
                "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
                (meeting_id, normalized_speaker_id),
            ).fetchone()
        result = self._speaker_dict(updated)
        result["backfilled_segment_count"] = int(segment_result.rowcount)
        result["backfilled_paragraph_count"] = int(paragraph_result.rowcount)
        return result

    def _rebuild_semantic_paragraph_locked(
        self,
        *,
        meeting_id: str,
        paragraph_id: str,
        now_ms: int,
    ) -> dict[str, Any]:
        paragraph = self._conn.execute(
            "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? AND paragraph_id = ?",
            (meeting_id, paragraph_id),
        ).fetchone()
        if paragraph is None:
            raise KeyError(f"semantic paragraph not found: {meeting_id}/{paragraph_id}")
        checkpoints = self._conn.execute(
            "SELECT c.*, segment.speaker_id AS speaker_id, "
            "segment.speaker_label AS speaker_label, "
            "segment.speaker_confidence AS speaker_confidence FROM asr_checkpoints c "
            "JOIN semantic_paragraph_checkpoints pc ON pc.meeting_id = c.meeting_id "
            "AND pc.checkpoint_id = c.checkpoint_id "
            "JOIN transcript_segments segment ON segment.meeting_id = c.meeting_id "
            "AND segment.segment_id = c.checkpoint_id "
            "WHERE pc.meeting_id = ? AND pc.paragraph_id = ? "
            "ORDER BY pc.ordinal",
            (meeting_id, paragraph_id),
        ).fetchall()
        if not checkpoints:
            raise RuntimeError(f"semantic paragraph has no checkpoints: {paragraph_id}")
        text = ""
        for checkpoint in checkpoints:
            text = _merge_semantic_checkpoint_text(text, checkpoint["normalized_text"] or checkpoint["text"])
        end_ms = max(int(checkpoint["ended_at_ms"] or checkpoint["started_at_ms"] or 0) for checkpoint in checkpoints)
        first_speaker_id = checkpoints[0]["speaker_id"]
        has_one_speaker = all(checkpoint["speaker_id"] == first_speaker_id for checkpoint in checkpoints)
        speaker_id = first_speaker_id if has_one_speaker else None
        speaker_label = checkpoints[0]["speaker_label"] if speaker_id is not None else None
        confidence_values = [checkpoint["speaker_confidence"] for checkpoint in checkpoints]
        speaker_confidence = (
            min(float(value) for value in confidence_values)
            if speaker_id is not None and all(value is not None for value in confidence_values)
            else None
        )
        changed = (
            paragraph["text"] != text
            or paragraph["end_ms"] != end_ms
            or paragraph["speaker_id"] != speaker_id
            or paragraph["speaker_label"] != speaker_label
            or paragraph["speaker_confidence"] != speaker_confidence
        )
        self._conn.execute(
            "UPDATE semantic_paragraphs SET text = ?, end_ms = ?, speaker_id = ?, "
            "speaker_label = ?, speaker_confidence = ?, revision = revision + ?, "
            "updated_at_ms = ? WHERE meeting_id = ? AND paragraph_id = ?",
            (
                text,
                end_ms,
                speaker_id,
                speaker_label,
                speaker_confidence,
                int(changed),
                now_ms,
                meeting_id,
                paragraph_id,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? AND paragraph_id = ?",
            (meeting_id, paragraph_id),
        ).fetchone()
        return self._semantic_paragraph_dict(row, checkpoint_ids=[str(item["checkpoint_id"]) for item in checkpoints])

    def _migrate_semantic_paragraph_projection(self) -> None:
        """Rebuild derived reading blocks when deterministic grouping rules change."""

        with self._write_transaction():
            meeting_rows = self._conn.execute(
                "SELECT DISTINCT meeting_id FROM semantic_paragraphs "
                "WHERE projection_version < ? ORDER BY meeting_id",
                (SEMANTIC_PARAGRAPH_PROJECTION_VERSION,),
            ).fetchall()
            for meeting_row in meeting_rows:
                meeting_id = str(meeting_row["meeting_id"])
                checkpoints = self._conn.execute(
                    "SELECT checkpoint.*, segment.segment_id AS segment_id, "
                    "segment.source_track AS source_track, segment.speaker_id AS speaker_id, "
                    "segment.speaker_label AS speaker_label, "
                    "segment.speaker_confidence AS speaker_confidence "
                    "FROM asr_checkpoints checkpoint "
                    "JOIN transcript_segments segment ON segment.meeting_id = checkpoint.meeting_id "
                    "AND segment.segment_id = checkpoint.checkpoint_id "
                    "WHERE checkpoint.meeting_id = ? AND segment.duplicate_of_segment_id IS NULL "
                    "ORDER BY checkpoint.transcript_seq",
                    (meeting_id,),
                ).fetchall()
                if not checkpoints:
                    continue
                self._conn.execute(
                    "DELETE FROM semantic_paragraph_checkpoints WHERE meeting_id = ?",
                    (meeting_id,),
                )
                self._conn.execute(
                    "DELETE FROM semantic_paragraphs WHERE meeting_id = ?",
                    (meeting_id,),
                )
                for checkpoint in checkpoints:
                    self._project_semantic_paragraph_locked(
                        meeting_id=meeting_id,
                        checkpoint=dict(checkpoint),
                        now_ms=int(checkpoint["updated_at_ms"] or checkpoint["created_at_ms"] or 0),
                    )
                meeting = self._conn.execute(
                    "SELECT state, updated_at_ms FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                if meeting is not None and str(meeting["state"]) != "live":
                    self._conn.execute(
                        "UPDATE semantic_paragraphs SET status = 'stable', updated_at_ms = MAX(updated_at_ms, ?) "
                        "WHERE meeting_id = ? AND status = 'active'",
                        (int(meeting["updated_at_ms"] or 0), meeting_id),
                    )

    def _migrate_source_less_replay_duplicates(self) -> None:
        """Repair legacy finals replayed without their original source track."""

        now_ms = int(time.time() * 1_000)
        with self._write_transaction():
            replay_rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE source_track IS NULL "
                "AND duplicate_of_segment_id IS NULL AND started_at_ms IS NOT NULL "
                "AND ended_at_ms IS NOT NULL ORDER BY meeting_id, transcript_seq"
            ).fetchall()
            for replay in replay_rows:
                duplicate_match = self._find_source_duplicate_locked(
                    meeting_id=str(replay["meeting_id"]),
                    source_track=None,
                    normalized_text=str(replay["normalized_text"]),
                    started_at_ms=int(replay["started_at_ms"]),
                    ended_at_ms=int(replay["ended_at_ms"]),
                    before_transcript_seq=int(replay["transcript_seq"]),
                )
                if duplicate_match is None:
                    continue

                meeting_id = str(replay["meeting_id"])
                segment_id = str(replay["segment_id"])
                duplicate_of_segment_id = str(duplicate_match[0]["segment_id"])
                similarity = float(duplicate_match[1])
                paragraph_rows = self._conn.execute(
                    "SELECT paragraph_id FROM semantic_paragraph_checkpoints "
                    "WHERE meeting_id = ? AND checkpoint_id = ?",
                    (meeting_id, segment_id),
                ).fetchall()

                self._conn.execute(
                    "UPDATE transcript_segments SET duplicate_of_segment_id = ?, "
                    "source_duplicate_similarity = ?, correction_status = 'no_change', "
                    "correction_error_class = NULL, updated_at_ms = MAX(updated_at_ms, ?) "
                    "WHERE meeting_id = ? AND segment_id = ?",
                    (duplicate_of_segment_id, similarity, now_ms, meeting_id, segment_id),
                )
                self._conn.execute(
                    "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, lease_until_ms = NULL, "
                    "error_class = 'evidence_superseded', completed_at_ms = COALESCE(completed_at_ms, ?), "
                    "updated_at_ms = MAX(updated_at_ms, ?) WHERE meeting_id = ? "
                    "AND evidence_segment_id = ? "
                    "AND status IN ('pending', 'running', 'retry_wait', 'succeeded', 'failed')",
                    (now_ms, now_ms, meeting_id, segment_id),
                )
                self._conn.execute(
                    "UPDATE suggestions SET status = 'superseded', updated_at_ms = MAX(updated_at_ms, ?) "
                    "WHERE meeting_id = ? AND evidence_segment_id = ? "
                    "AND status IN ('draft', 'committed')",
                    (now_ms, meeting_id, segment_id),
                )
                self._conn.execute(
                    "DELETE FROM semantic_paragraph_checkpoints "
                    "WHERE meeting_id = ? AND checkpoint_id = ?",
                    (meeting_id, segment_id),
                )
                for paragraph_row in paragraph_rows:
                    paragraph_id = str(paragraph_row["paragraph_id"])
                    checkpoint_count = int(
                        self._conn.execute(
                            "SELECT COUNT(*) FROM semantic_paragraph_checkpoints "
                            "WHERE meeting_id = ? AND paragraph_id = ?",
                            (meeting_id, paragraph_id),
                        ).fetchone()[0]
                    )
                    if checkpoint_count == 0:
                        self._conn.execute(
                            "DELETE FROM semantic_paragraphs "
                            "WHERE meeting_id = ? AND paragraph_id = ?",
                            (meeting_id, paragraph_id),
                        )
                    else:
                        self._rebuild_semantic_paragraph_locked(
                            meeting_id=meeting_id,
                            paragraph_id=paragraph_id,
                            now_ms=now_ms,
                        )

    def _project_semantic_paragraph_locked(
        self,
        *,
        meeting_id: str,
        checkpoint: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any]:
        checkpoint_id = _required(str(checkpoint.get("segment_id") or ""), "checkpoint.segment_id")
        final_id = _required(str(checkpoint.get("final_id") or ""), "checkpoint.final_id")
        transcript_seq = _positive_int_or_error(checkpoint.get("transcript_seq"), "checkpoint.transcript_seq")
        text = _required(str(checkpoint.get("text") or ""), "checkpoint.text")
        normalized_text = _required(
            str(checkpoint.get("normalized_text") or text),
            "checkpoint.normalized_text",
        )
        started_at_ms = checkpoint.get("started_at_ms")
        ended_at_ms = checkpoint.get("ended_at_ms")
        speaker_id = checkpoint.get("speaker_id")
        speaker_label = checkpoint.get("speaker_label")
        speaker_confidence = checkpoint.get("speaker_confidence")
        source_track = _validated_transcript_source_track(checkpoint.get("source_track"))
        self._conn.execute(
            "INSERT INTO asr_checkpoints ("
            "meeting_id, checkpoint_id, final_id, transcript_seq, text, normalized_text, "
            "started_at_ms, ended_at_ms, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(meeting_id, checkpoint_id) DO UPDATE SET "
            "text = excluded.text, normalized_text = excluded.normalized_text, "
            "started_at_ms = excluded.started_at_ms, ended_at_ms = excluded.ended_at_ms, "
            "updated_at_ms = excluded.updated_at_ms",
            (
                meeting_id,
                checkpoint_id,
                final_id,
                transcript_seq,
                text,
                normalized_text,
                started_at_ms,
                ended_at_ms,
                now_ms,
                now_ms,
            ),
        )
        existing_mapping = self._conn.execute(
            "SELECT paragraph_id FROM semantic_paragraph_checkpoints WHERE meeting_id = ? AND checkpoint_id = ?",
            (meeting_id, checkpoint_id),
        ).fetchone()
        if existing_mapping is not None:
            return self._rebuild_semantic_paragraph_locked(
                meeting_id=meeting_id,
                paragraph_id=str(existing_mapping["paragraph_id"]),
                now_ms=now_ms,
            )

        active = self._conn.execute(
            "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? AND status = 'active' "
            "ORDER BY start_ms DESC, paragraph_id DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        should_stabilize = False
        if active is not None:
            checkpoint_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM semantic_paragraph_checkpoints "
                    "WHERE meeting_id = ? AND paragraph_id = ?",
                    (meeting_id, active["paragraph_id"]),
                ).fetchone()[0]
            )
            last_checkpoint = self._conn.execute(
                "SELECT c.*, segment.source_track AS source_track, segment.speaker_id AS speaker_id "
                "FROM asr_checkpoints c "
                "JOIN semantic_paragraph_checkpoints pc ON pc.meeting_id = c.meeting_id "
                "AND pc.checkpoint_id = c.checkpoint_id "
                "JOIN transcript_segments segment ON segment.meeting_id = c.meeting_id "
                "AND segment.segment_id = c.checkpoint_id "
                "WHERE pc.meeting_id = ? AND pc.paragraph_id = ? "
                "ORDER BY pc.ordinal DESC LIMIT 1",
                (meeting_id, active["paragraph_id"]),
            ).fetchone()
            gap_ms = (
                int(started_at_ms) - int(last_checkpoint["ended_at_ms"])
                if last_checkpoint is not None
                and started_at_ms is not None
                and last_checkpoint["ended_at_ms"] is not None
                else 0
            )
            active_duration_ms = int(active["end_ms"] or active["start_ms"] or 0) - int(
                active["start_ms"] or 0
            )
            active_text = str(active["text"] or "").strip()
            sentence_count = _semantic_sentence_count(active_text)
            has_readable_body = (
                checkpoint_count >= 2
                and active_duration_ms >= SEMANTIC_PARAGRAPH_MIN_DURATION_MS
                and sentence_count >= SEMANTIC_PARAGRAPH_MIN_SENTENCES
            )
            reached_target = (
                checkpoint_count >= 2
                and (
                    active_duration_ms >= SEMANTIC_PARAGRAPH_TARGET_MAX_DURATION_MS
                    or len(active_text) >= SEMANTIC_PARAGRAPH_TARGET_MAX_CHARACTERS
                    or sentence_count >= SEMANTIC_PARAGRAPH_TARGET_MAX_SENTENCES
                )
            )
            reached_hard_limit = (
                checkpoint_count >= 2
                and (
                    active_duration_ms >= SEMANTIC_PARAGRAPH_HARD_MAX_DURATION_MS
                    or len(active_text) >= SEMANTIC_PARAGRAPH_HARD_MAX_CHARACTERS
                )
            )
            source_track_changed = bool(
                last_checkpoint is not None
                and source_track in DUAL_RECORDING_TRACKS
                and str(last_checkpoint["source_track"] or "") in DUAL_RECORDING_TRACKS
                and source_track != str(last_checkpoint["source_track"])
            )
            should_stabilize = (
                gap_ms >= SEMANTIC_PARAGRAPH_GAP_MS
                or reached_hard_limit
                or has_readable_body
                or (
                    active_duration_ms >= SEMANTIC_PARAGRAPH_MIN_DURATION_MS
                    and sentence_count > 0
                    and reached_target
                )
                # A microphone and system-audio track can contain two different
                # speakers at the same time. Keep those evidence streams in
                # separate paragraphs; exact cross-track duplicates are removed
                # earlier by _find_source_duplicate_locked.
                or source_track_changed
            )
            if should_stabilize:
                self._conn.execute(
                    "UPDATE semantic_paragraphs SET status = 'stable', updated_at_ms = ? "
                    "WHERE meeting_id = ? AND paragraph_id = ? AND status = 'active'",
                    (now_ms, meeting_id, active["paragraph_id"]),
                )

        if active is None or should_stabilize:
            paragraph_id = _stable_id("paragraph", meeting_id, checkpoint_id)
            self._conn.execute(
                "INSERT INTO semantic_paragraphs ("
                "meeting_id, paragraph_id, revision, text, start_ms, end_ms, speaker_id, "
                "speaker_label, speaker_confidence, status, created_at_ms, updated_at_ms, projection_version) "
                "VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)",
                (
                    meeting_id,
                    paragraph_id,
                    normalized_text,
                    started_at_ms,
                    ended_at_ms,
                    speaker_id,
                    speaker_label,
                    speaker_confidence,
                    now_ms,
                    now_ms,
                    SEMANTIC_PARAGRAPH_PROJECTION_VERSION,
                ),
            )
        else:
            paragraph_id = str(active["paragraph_id"])
        ordinal = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(ordinal), -1) + 1 FROM semantic_paragraph_checkpoints "
                "WHERE meeting_id = ? AND paragraph_id = ?",
                (meeting_id, paragraph_id),
            ).fetchone()[0]
        )
        self._conn.execute(
            "INSERT INTO semantic_paragraph_checkpoints (meeting_id, paragraph_id, checkpoint_id, ordinal) "
            "VALUES (?, ?, ?, ?)",
            (meeting_id, paragraph_id, checkpoint_id, ordinal),
        )
        return self._rebuild_semantic_paragraph_locked(
            meeting_id=meeting_id,
            paragraph_id=paragraph_id,
            now_ms=now_ms,
        )

    def _find_source_duplicate_locked(
        self,
        *,
        meeting_id: str,
        source_track: str | None,
        normalized_text: str,
        started_at_ms: int | None,
        ended_at_ms: int | None,
        before_transcript_seq: int | None = None,
    ) -> tuple[sqlite3.Row, float] | None:
        parameters: list[Any]
        if source_track in DUAL_RECORDING_TRACKS:
            candidate_clause = (
                "source_track IN ('microphone', 'system_audio') AND source_track != ?"
            )
            parameters = [meeting_id, source_track]
        elif source_track is None and started_at_ms is not None and ended_at_ms is not None:
            # Recovery replay may lose its source prefix. Exact timing keeps
            # this path narrow enough to preserve legitimate repeated speech.
            candidate_clause = (
                "source_track IN ('microphone', 'system_audio') "
                "AND started_at_ms = ? AND ended_at_ms = ?"
            )
            parameters = [meeting_id, int(started_at_ms), int(ended_at_ms)]
        else:
            return None
        if before_transcript_seq is not None:
            candidate_clause += " AND transcript_seq < ?"
            parameters.append(int(before_transcript_seq))
        candidates = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            f"AND {candidate_clause} AND duplicate_of_segment_id IS NULL "
            "ORDER BY transcript_seq DESC LIMIT 24",
            parameters,
        ).fetchall()
        best: tuple[sqlite3.Row, float] | None = None
        for candidate in candidates:
            if not _source_duplicate_timeline_matches(
                started_at_ms=started_at_ms,
                ended_at_ms=ended_at_ms,
                candidate_started_at_ms=candidate["started_at_ms"],
                candidate_ended_at_ms=candidate["ended_at_ms"],
            ):
                continue
            candidate_text = str(candidate["normalized_text"])
            replay_text = _source_duplicate_text(normalized_text)
            candidate_replay_text = _source_duplicate_text(candidate_text)
            similarity = (
                1.0
                if source_track is None
                and replay_text
                and replay_text == candidate_replay_text
                else _source_duplicate_similarity(normalized_text, candidate_text)
            )
            if similarity < SOURCE_DUPLICATE_MIN_SIMILARITY:
                continue
            if best is None or similarity > best[1]:
                best = (candidate, similarity)
        return best

    def commit_final_and_enqueue(
        self,
        *,
        meeting_id: str,
        final_id: str,
        segment_id: str,
        text: str,
        normalized_text: str,
        started_at_ms: int | None,
        ended_at_ms: int | None,
        evidence_hash: str,
        now_ms: int,
        speaker_id: str | None = None,
        speaker_confidence: float | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        max_attempts: int = 3,
        enqueue_jobs: bool = True,
        enqueue_intelligence: bool = True,
        source_track: str | None = None,
        enqueue_answer: bool | None = None,
        answer_trigger_type: str = "delta",
    ) -> dict[str, Any]:
        """Commit one final and its derived jobs as a single durable unit."""

        meeting_id = _required(meeting_id, "meeting_id")
        final_id = _required(final_id, "final_id")
        if answer_trigger_type not in {"delta", "discussion"}:
            raise ValueError("unsupported answer trigger type")
        segment_id = _required(segment_id, "segment_id")
        text = _required(text, "text")
        normalized_text = _required(normalized_text, "normalized_text")
        evidence_hash = _required(evidence_hash, "evidence_hash")
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        normalized_speaker_confidence = _validated_speaker_confidence(
            speaker_confidence,
            speaker_id=normalized_speaker_id,
        )
        normalized_source_track = _validated_transcript_source_track(source_track)
        should_enqueue_answer = (
            normalized_source_track == "system_audio"
            if enqueue_answer is None
            else bool(enqueue_answer)
        )
        now_ms = max(0, int(now_ms))
        max_attempts = int(max_attempts)
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")

        event_id = _stable_id("evt", meeting_id, f"transcript.final:{final_id}")
        correction_job_id = _stable_id("job", meeting_id, final_id, "correction")
        suggestion_job_id = _stable_id("job", meeting_id, final_id, "suggestion")
        answer_job_id = _stable_id("job", meeting_id, final_id, "answer")
        generation_id = f"suggestion:{meeting_id}:{final_id}"
        answer_generation_id = f"answer:{meeting_id}:{final_id}"
        intelligence_job_id: str | None = None

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            self._conn.execute(
                "INSERT INTO meetings ("
                "id, state, title, title_source, started_at_ms, latest_seq, revision, created_at_ms, updated_at_ms"
                ") VALUES (?, 'live', ?, 'fallback', ?, 0, 1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "state = CASE WHEN meetings.state = 'ended' THEN meetings.state ELSE 'live' END, "
                "updated_at_ms = excluded.updated_at_ms",
                (meeting_id, fallback_meeting_title(now_ms), started_at_ms, now_ms, now_ms),
            )
            speaker_label: str | None = None
            if normalized_speaker_id is not None:
                speaker_row = self._ensure_meeting_speaker_locked(
                    meeting_id=meeting_id,
                    speaker_id=normalized_speaker_id,
                    now_ms=now_ms,
                )
                speaker_label = str(speaker_row["speaker_label"])
            existing = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND final_id = ?",
                (meeting_id, final_id),
            ).fetchone()
            created = existing is None
            duplicate_match = (
                self._find_source_duplicate_locked(
                    meeting_id=meeting_id,
                    source_track=normalized_source_track,
                    normalized_text=normalized_text,
                    started_at_ms=started_at_ms,
                    ended_at_ms=ended_at_ms,
                )
                if existing is None
                else None
            )
            duplicate_of_segment_id = (
                str(duplicate_match[0]["segment_id"])
                if duplicate_match is not None
                else str(existing["duplicate_of_segment_id"])
                if existing is not None and existing["duplicate_of_segment_id"] is not None
                else None
            )
            source_duplicate_similarity = (
                float(duplicate_match[1])
                if duplicate_match is not None
                else float(existing["source_duplicate_similarity"])
                if existing is not None and existing["source_duplicate_similarity"] is not None
                else None
            )
            if existing is None:
                conflicting_segment = self._conn.execute(
                    "SELECT final_id FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (meeting_id, segment_id),
                ).fetchone()
                if conflicting_segment is not None:
                    raise ValueError(f"segment_id {segment_id!r} already belongs to a different final")
                transcript_seq = int(
                    self._conn.execute(
                        "SELECT COALESCE(MAX(transcript_seq), 0) + 1 FROM transcript_segments WHERE meeting_id = ?",
                        (meeting_id,),
                    ).fetchone()[0]
                )
                self._conn.execute(
                    "INSERT INTO transcript_segments ("
                    "meeting_id, segment_id, final_id, transcript_seq, text, "
                    "normalized_text, started_at_ms, ended_at_ms, source_track, "
                    "duplicate_of_segment_id, source_duplicate_similarity, speaker_id, speaker_label, "
                    "speaker_confidence, revision, evidence_hash, correction_status, created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                    (
                        meeting_id,
                        segment_id,
                        final_id,
                        transcript_seq,
                        text,
                        normalized_text,
                        started_at_ms,
                        ended_at_ms,
                        normalized_source_track,
                        duplicate_of_segment_id,
                        source_duplicate_similarity,
                        normalized_speaker_id,
                        speaker_label,
                        normalized_speaker_confidence,
                        evidence_hash,
                        "no_change" if duplicate_of_segment_id is not None else "pending",
                        now_ms,
                        now_ms,
                    ),
                )
                payload = {
                    "segment_id": segment_id,
                    "final_id": final_id,
                    "transcript_seq": transcript_seq,
                    "text": text,
                    "normalized_text": normalized_text,
                    "started_at_ms": started_at_ms,
                    "ended_at_ms": ended_at_ms,
                    "source_track": normalized_source_track,
                    "duplicate_of_segment_id": duplicate_of_segment_id,
                    "source_duplicate_similarity": source_duplicate_similarity,
                    "speaker_id": normalized_speaker_id,
                    "speaker_label": speaker_label,
                    "speaker_confidence": normalized_speaker_confidence,
                    "revision": 1,
                    "evidence_hash": evidence_hash,
                }
                event_seq = self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=(
                        "transcript.segment.source_duplicate"
                        if duplicate_of_segment_id is not None
                        else "transcript.segment.finalized"
                    ),
                    aggregate_type="transcript_segment",
                    aggregate_id=segment_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"transcript.final:{final_id}",
                    payload=payload,
                    correlation_id=correlation_id,
                    causation_id=causation_id,
                )
                if duplicate_of_segment_id is None:
                    coverage_status = "pending" if enqueue_intelligence else "excluded"
                    coverage_reason = None if enqueue_intelligence else "legacy_analysis_disabled"
                else:
                    coverage_status = "excluded"
                    coverage_reason = "source_duplicate"
                self._conn.execute(
                    "INSERT OR IGNORE INTO intelligence_input_coverage ("
                    "meeting_id, event_seq, segment_id, revision, status, failure_reason, "
                    "input_transcript_seq, input_text_hash, created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?)",
                    (
                        meeting_id,
                        event_seq,
                        segment_id,
                        coverage_status,
                        coverage_reason,
                        transcript_seq,
                        evidence_hash,
                        now_ms,
                        now_ms,
                    ),
                )
                if duplicate_of_segment_id is None:
                    self._invalidate_review_sources_locked(
                        meeting_id=meeting_id, now_ms=now_ms, source_id=event_id,
                    )
                    self._update_meeting_state_locked(
                        meeting_id=meeting_id,
                        segments=[payload],
                        now_ms=now_ms,
                        causation_id=event_id,
                    )
            else:
                transcript_seq = int(existing["transcript_seq"])
                event_row = self._conn.execute(
                    "SELECT seq FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                    (meeting_id, f"transcript.final:{final_id}"),
                ).fetchone()
                if event_row is None:
                    raise RuntimeError("committed transcript final is missing its outbox event")
                event_seq = int(event_row["seq"])
                expected = {
                    "segment_id": segment_id,
                    "text": text,
                    "normalized_text": normalized_text,
                    "started_at_ms": started_at_ms,
                    "ended_at_ms": ended_at_ms,
                    "source_track": normalized_source_track,
                    "speaker_id": normalized_speaker_id,
                    "speaker_label": speaker_label,
                    "speaker_confidence": normalized_speaker_confidence,
                    "evidence_hash": evidence_hash,
                }
                conflicts = {key: (existing[key], value) for key, value in expected.items() if existing[key] != value}
                if conflicts:
                    raise ValueError(f"final_id {final_id!r} was retried with conflicting content: {conflicts}")

            checkpoint_row = (
                self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (meeting_id, segment_id),
                ).fetchone()
                if duplicate_of_segment_id is None
                else None
            )
            paragraph_projection: dict[str, Any] | None = None
            if checkpoint_row is not None:
                paragraph_projection = self._project_semantic_paragraph_locked(
                    meeting_id=meeting_id,
                    checkpoint={
                        "segment_id": checkpoint_row["segment_id"],
                        "final_id": checkpoint_row["final_id"],
                        "transcript_seq": checkpoint_row["transcript_seq"],
                        "text": checkpoint_row["text"],
                        "normalized_text": checkpoint_row["normalized_text"],
                        "started_at_ms": checkpoint_row["started_at_ms"],
                        "ended_at_ms": checkpoint_row["ended_at_ms"],
                        "speaker_id": checkpoint_row["speaker_id"],
                        "speaker_label": checkpoint_row["speaker_label"],
                        "speaker_confidence": checkpoint_row["speaker_confidence"],
                        "source_track": checkpoint_row["source_track"],
                    },
                    now_ms=now_ms,
                )

            effective_enqueue_jobs = enqueue_jobs and duplicate_of_segment_id is None
            if effective_enqueue_jobs:
                job_specs: list[tuple[str, str, int, str | None, int]] = []
                if self.semantic_projection_mode == "llm_first" and enqueue_intelligence:
                    if paragraph_projection is None:
                        raise RuntimeError("LLM-first intelligence requires a semantic paragraph")
                    paragraph_id = str(paragraph_projection["paragraph_id"])
                    paragraph_revision = int(paragraph_projection["revision"])
                    # Older databases may have intelligence rows created before
                    # absolute deadlines were introduced. Backfill those rows
                    # from their original creation time before deciding whether
                    # a new final can coalesce into them.
                    self._conn.execute(
                        "UPDATE jobs SET deadline_at_ms = created_at_ms + ? "
                        "WHERE meeting_id = ? AND kind = 'intelligence' "
                        "AND deadline_at_ms IS NULL",
                        (INTELLIGENCE_REALTIME_BUDGET_MS, meeting_id),
                    )
                    recent_jobs = self._conn.execute(
                        "SELECT id, status, input_transcript_seq, deadline_at_ms, created_at_ms FROM jobs "
                        "WHERE meeting_id = ? AND kind = 'intelligence' "
                        "AND trigger_type IN ('delta', 'transcript_delta') "
                        "ORDER BY input_transcript_seq DESC, created_at_ms DESC, id DESC LIMIT 2",
                        (meeting_id,),
                    ).fetchall()
                    latest_job = recent_jobs[0] if recent_jobs else None
                    previous_batch_end = (
                        int(recent_jobs[1]["input_transcript_seq"] or 0)
                        if len(recent_jobs) > 1
                        else 0
                    )
                    latest_has_applied_event = (
                        latest_job is not None
                        and self._conn.execute(
                            "SELECT 1 FROM meeting_events WHERE meeting_id = ? "
                            "AND idempotency_key = ? LIMIT 1",
                            (meeting_id, f"meeting.intelligence.applied:{latest_job['id']}"),
                        ).fetchone()
                        is not None
                    )
                    coalescible_job = (
                        latest_job
                        if latest_job is not None
                        and not latest_has_applied_event
                        and str(latest_job["status"]) in {"pending", "retry_wait"}
                        and latest_job["deadline_at_ms"] is not None
                        and int(latest_job["deadline_at_ms"]) > now_ms
                        and transcript_seq - previous_batch_end <= INTELLIGENCE_MAX_BATCH_SEGMENTS
                        else None
                    )
                    intelligence_job_id = (
                        str(coalescible_job["id"])
                        if coalescible_job is not None
                        else _stable_id(
                            "job",
                            meeting_id,
                            paragraph_id,
                            str(paragraph_revision),
                            # A settled intelligence job must never absorb a
                            # later final just because the semantic paragraph
                            # revision is unchanged. Reuse the prior ID only
                            # for an actually coalescible pending job above;
                            # once it has settled, final_id makes the new
                            # durable turn independently addressable.
                            final_id,
                            "intelligence",
                        )
                    )
                    job_specs.append(
                        (
                            "intelligence",
                            intelligence_job_id,
                            120,
                            f"intelligence:{meeting_id}:{paragraph_id}:{paragraph_revision}",
                            paragraph_revision,
                        )
                    )
                    if should_enqueue_answer:
                        job_specs.append(
                            (
                                "answer",
                                answer_job_id,
                                140,
                                answer_generation_id,
                                transcript_seq,
                            )
                        )
                    # Keep realtime intelligence ahead of live correction in
                    # the durable metadata as well as at handler admission.
                    # The executor currently claims lanes independently, so
                    # the app-level priority gate remains authoritative.
                    job_specs.append(("correction", correction_job_id, 80, None, transcript_seq))
                elif self.semantic_projection_mode == "llm_first":
                    # Participation schedules its semantic reads separately;
                    # correction remains durable even with legacy analysis off.
                    job_specs.append(("correction", correction_job_id, 80, None, transcript_seq))
                    if should_enqueue_answer:
                        job_specs.append(("answer", answer_job_id, 140, answer_generation_id, transcript_seq))
                else:
                    job_specs.extend(
                        (
                            ("correction", correction_job_id, 100, None, transcript_seq),
                        )
                    )
                    if enqueue_intelligence:
                        job_specs.append(("suggestion", suggestion_job_id, 90, generation_id, transcript_seq))
                for kind, job_id, priority, job_generation_id, input_version in job_specs:
                    # The budget starts when ASR committed the first final for
                    # this job. Coalescing later finals must never move it.
                    deadline_at_ms = (
                        intelligence_deadline_at_ms(now_ms)
                        if kind == "intelligence"
                        else None
                    )
                    existing_deadline_at_ms: int | None = None
                    if kind == "intelligence" and coalescible_job is not None:
                        existing_deadline_at_ms = (
                            int(coalescible_job["deadline_at_ms"])
                            if coalescible_job["deadline_at_ms"] is not None
                            else intelligence_deadline_at_ms(int(coalescible_job["created_at_ms"]))
                        )
                    effective_deadline_at_ms = (
                        existing_deadline_at_ms
                        if existing_deadline_at_ms is not None
                        else deadline_at_ms
                    )
                    next_attempt_at_ms = (
                        intelligence_next_attempt_at_ms(
                            now_ms=now_ms,
                            deadline_at_ms=int(effective_deadline_at_ms),
                            debounce_ms=self.intelligence_debounce_ms,
                        )
                        if kind == "intelligence"
                        else now_ms
                    )
                    self._conn.execute(
                        "INSERT OR IGNORE INTO jobs ("
                        "id, meeting_id, kind, status, priority, input_transcript_seq, "
                        "input_version, evidence_segment_id, evidence_hash, generation_id, "
                        "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
                        "deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms"
                        ") VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
                        (
                            job_id,
                            meeting_id,
                            kind,
                            priority,
                            transcript_seq,
                            input_version,
                            segment_id,
                            evidence_hash,
                            job_generation_id,
                            f"{kind}:{meeting_id}:{final_id}",
                            max_attempts,
                            next_attempt_at_ms,
                            deadline_at_ms,
                            now_ms if kind == "intelligence" else None,
                            now_ms,
                            now_ms,
                        ),
                    )
                    if kind == "answer" and created:
                        self._conn.execute(
                            "UPDATE jobs SET trigger_type = ? WHERE id = ?",
                            (answer_trigger_type, job_id),
                        )
                    if kind == "intelligence":
                        # A replay of an already committed final is idempotent:
                        # it must not move the original evidence clock or wake
                        # a job that the first commit already scheduled.
                        if not created:
                            continue
                        self._conn.execute(
                            "UPDATE jobs SET input_transcript_seq = ?, input_version = ?, "
                            "evidence_segment_id = ?, evidence_hash = ?, generation_id = ?, "
                            "next_attempt_at_ms = ?, deadline_at_ms = COALESCE(deadline_at_ms, ?), "
                            "final_committed_at_ms = COALESCE(final_committed_at_ms, ?), "
                            "job_started_at_ms = NULL, decision_completed_at_ms = NULL, "
                            "projected_at_ms = NULL, updated_at_ms = ? "
                            "WHERE id = ? AND status IN ('pending', 'retry_wait')",
                            (
                                transcript_seq,
                                input_version,
                                segment_id,
                                evidence_hash,
                                job_generation_id,
                                next_attempt_at_ms,
                                effective_deadline_at_ms,
                                now_ms,
                                now_ms,
                                job_id,
                            ),
                        )

        return {
            "created": created,
            "meeting_id": meeting_id,
            "segment_id": segment_id,
            "final_id": final_id,
            "event_id": event_id,
            "event_seq": event_seq,
            "transcript_seq": transcript_seq,
            "source_track": normalized_source_track,
            "source_duplicate": duplicate_of_segment_id is not None,
            "duplicate_of_segment_id": duplicate_of_segment_id,
            "source_duplicate_similarity": source_duplicate_similarity,
            "job_ids": (
                (
                    {
                        "correction": correction_job_id,
                        **({"intelligence": intelligence_job_id} if intelligence_job_id is not None else {}),
                        **(
                            {"answer": answer_job_id}
                            if should_enqueue_answer
                            else {}
                        ),
                    }
                    if self.semantic_projection_mode == "llm_first"
                    else {"correction": correction_job_id,
                          **({"suggestion": suggestion_job_id} if enqueue_intelligence else {})}
                )
                if effective_enqueue_jobs
                else {}
            ),
        }

    def enqueue_user_coach_request(
        self,
        *,
        meeting_id: str,
        user_request: str,
        idempotency_key: str,
        now_ms: int,
        answer_id: str | None = None,
        intent: str | None = None,
        topic_id: str | None = None,
        expected_basis_revision: int | None = None,
        selected_segment_ids: Sequence[str] = (),
        source_evidence: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        """Persist one explicit live-meeting coach request over current evidence."""

        meeting_id = _required(meeting_id, "meeting_id")
        intent, user_request = participation_request(intent, user_request)
        if not user_request:
            raise ValueError("user_request must not be empty")
        if len(user_request) > 4_000:
            raise ValueError("user_request must not exceed 4000 characters")
        idempotency_key = _required(idempotency_key, "idempotency_key")
        if len(idempotency_key) > 240 or any(ord(character) < 32 for character in idempotency_key):
            raise ValueError("idempotency_key is invalid")
        now_ms = max(0, int(now_ms))
        answer_id = str(answer_id or "").strip() or None
        fingerprint = hashlib.sha256(_json_dump({"intent": intent, "request": user_request, "answer_id": answer_id,
                                                 "topic_id": topic_id, "expected_basis_revision": expected_basis_revision,
                                                 "selected_segment_ids": list(selected_segment_ids)}).encode()).hexdigest()
        if self.semantic_projection_mode != "llm_first":
            raise ValueError("realtime coach requires llm_first semantic projection")
        with self._write_transaction():
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if meeting is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            if str(meeting["state"]) != "live":
                raise ValueError("meeting is not live")
            existing = self._conn.execute(
                "SELECT * FROM jobs WHERE idempotency_key = ? LIMIT 1",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                if str(existing["meeting_id"]) != meeting_id or str(existing["kind"]) != "intelligence":
                    raise ValueError("idempotency_key is already used by another job")
                prior_metadata = json.loads(existing["request_context_json"] or "{}")
                if intent is not None and prior_metadata.get("request_fingerprint") != fingerprint:
                    raise RuntimeError("participation idempotency conflict")
                return self._job_dict(existing)
            answer = None
            if answer_id is not None and intent is None:
                answer = self._conn.execute(
                    "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ? "
                    "AND kind = 'answer' AND status = 'committed'",
                    (meeting_id, answer_id),
                ).fetchone()
                if answer is None:
                    raise ValueError("committed answer not found")
            latest = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND segment_id = ? AND duplicate_of_segment_id IS NULL"
                if answer is not None
                else "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
                (meeting_id, str(answer["evidence_segment_id"]))
                if answer is not None
                else (meeting_id,),
            ).fetchone()
            if latest is None:
                raise ValueError("当前会议还没有可供教练分析的文字")
            paragraph = self._conn.execute(
                "SELECT paragraph.revision FROM semantic_paragraph_checkpoints mapping "
                "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
                "AND paragraph.paragraph_id = mapping.paragraph_id "
                "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
                (meeting_id, latest["segment_id"]),
            ).fetchone()
            if paragraph is None:
                raise ValueError("当前会议文字尚未形成可验证的语义段落")
            request_metadata = {}
            if intent is not None:
                request_metadata = self._freeze_participation_locked(
                    meeting_id=meeting_id, now_ms=now_ms, intent=intent, user_request=user_request,
                    topic_id=topic_id, expected_basis_revision=expected_basis_revision,
                    selected_segment_ids=selected_segment_ids, source_evidence=source_evidence,
                )
                request_metadata["request_fingerprint"] = fingerprint
                request_metadata["preempted_job_ids"] = self._preempt_automatic_analysis_locked(meeting_id, now_ms)
                self._bound_participation_packet(request_metadata)
            if answer_id is not None:
                self._conn.execute(
                    "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                    "lease_until_ms = NULL, error_class = 'superseded_by_user_request', "
                    "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
                    "WHERE meeting_id = ? AND kind = 'intelligence' "
                    "AND trigger_type = 'answer_ready' AND work_item_id = ? "
                    "AND status IN ('pending', 'retry_wait')",
                    (now_ms, now_ms, meeting_id, answer_id),
                )
            request_hash = hashlib.sha256(user_request.encode("utf-8")).hexdigest()[:24]
            job_id = _stable_id("job", meeting_id, "user_request", idempotency_key)
            generation_id = f"user-request:{meeting_id}:{answer_id or 'meeting'}:{request_hash}"
            deadline_at_ms = deep_intelligence_deadline_at_ms(now_ms)
            self._conn.execute(
                "INSERT INTO jobs ("
                "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
                "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, "
                "trigger_reference_seq, user_request, idempotency_key, attempts, max_attempts, "
                "next_attempt_at_ms, deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms,request_context_json"
                ") VALUES (?, ?, 'intelligence', 'pending', 130, ?, ?, ?, ?, ?, 'user_request', ?, ?, ?, ?, 0, 3, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    int(latest["transcript_seq"]),
                    int(paragraph["revision"]),
                    str(latest["segment_id"]),
                    str(latest["evidence_hash"]),
                    generation_id,
                    answer_id or job_id,
                    int(latest["transcript_seq"]),
                    user_request,
                    idempotency_key,
                    now_ms,
                    deadline_at_ms,
                    now_ms,
                    now_ms,
                    now_ms,
                    _json_dump(request_metadata),
                ),
            )
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._job_dict(row)

    def enqueue_answer_coach_request(
        self,
        *,
        meeting_id: str,
        answer_id: str,
        now_ms: int,
    ) -> dict[str, Any]:
        """Queue Pi's automatic second pass after a Fast Answer is committed."""

        meeting_id = _required(meeting_id, "meeting_id")
        answer_id = _required(answer_id, "answer_id")
        now_ms = max(0, int(now_ms))
        if self.semantic_projection_mode != "llm_first":
            raise ValueError("answer coaching requires llm_first semantic projection")
        with self._write_transaction():
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if meeting is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            if str(meeting["state"]) != "live":
                raise ValueError("meeting is not live")
            answer = self._conn.execute(
                "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ? "
                "AND kind = 'answer' AND status = 'committed'",
                (meeting_id, answer_id),
            ).fetchone()
            if answer is None:
                raise ValueError("committed answer not found")
            segment = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ? "
                "AND duplicate_of_segment_id IS NULL",
                (meeting_id, answer["evidence_segment_id"]),
            ).fetchone()
            if segment is None:
                raise ValueError("answer evidence segment not found")
            paragraph = self._conn.execute(
                "SELECT paragraph.revision FROM semantic_paragraph_checkpoints mapping "
                "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
                "AND paragraph.paragraph_id = mapping.paragraph_id "
                "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
                (meeting_id, segment["segment_id"]),
            ).fetchone()
            if paragraph is None:
                raise ValueError("answer evidence has no semantic paragraph")
            idempotency_key = f"intelligence:answer_ready:{answer_id}"
            existing = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
                "AND idempotency_key = ? LIMIT 1",
                (meeting_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                return self._job_dict(existing)
            job_id = _stable_id("job", meeting_id, "answer_ready", answer_id)
            deadline_at_ms = deep_intelligence_deadline_at_ms(now_ms)
            self._conn.execute(
                "INSERT INTO jobs ("
                "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
                "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, "
                "trigger_reference_seq, idempotency_key, attempts, max_attempts, "
                "next_attempt_at_ms, deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, 'intelligence', 'pending', 125, ?, ?, ?, ?, ?, 'answer_ready', "
                "?, ?, ?, 0, 3, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    int(segment["transcript_seq"]),
                    int(paragraph["revision"]),
                    str(segment["segment_id"]),
                    str(segment["evidence_hash"]),
                    f"answer-ready:{answer_id}",
                    answer_id,
                    int(segment["transcript_seq"]),
                    idempotency_key,
                    now_ms,
                    deadline_at_ms,
                    now_ms,
                    now_ms,
                    now_ms,
                ),
            )
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._job_dict(row)

    @staticmethod
    def _intelligence_input_coverage_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "event_seq": int(row["event_seq"]),
            "segment_id": row["segment_id"],
            "revision": int(row["revision"]),
            "status": row["status"],
            "run_id": row["run_id"],
            "failure_reason": row["failure_reason"],
            "input_transcript_seq": int(row["input_transcript_seq"]),
            "input_text_hash": row["input_text_hash"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def list_intelligence_input_coverage(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM intelligence_input_coverage WHERE meeting_id = ? "
                "ORDER BY event_seq", (meeting_id,)
            ).fetchall()
        return [self._intelligence_input_coverage_dict(row) for row in rows]

    def update_intelligence_input_coverage_for_job(
        self,
        *,
        job_id: str,
        status: str,
        now_ms: int,
        run_id: str | None = None,
        failure_reason: str | None = None,
    ) -> int:
        job_id = _required(job_id, "job_id")
        allowed = {"in_flight", "processed", "retryable_error", "terminal_error"}
        if status not in allowed:
            raise ValueError("unsupported intelligence input coverage status")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            job = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None or str(job["kind"]) != "intelligence":
                return 0
            segment_ids = self._job_evidence_segment_ids_locked(job)
            if not segment_ids:
                return 0
            placeholders = ",".join("?" for _ in segment_ids)
            params: list[Any] = [status, run_id, failure_reason, now_ms, str(job["meeting_id"]), *segment_ids]
            result = self._conn.execute(
                "UPDATE intelligence_input_coverage SET status = ?, run_id = COALESCE(?, run_id), "
                "failure_reason = ?, updated_at_ms = ? WHERE meeting_id = ? AND segment_id IN ("
                + placeholders + ") AND status NOT IN ('excluded', 'processed')",
                params,
            )
        return int(result.rowcount)

    def _job_evidence_segment_ids_locked(self, job_row: sqlite3.Row) -> list[str]:
        evidence_segment_id = str(job_row["evidence_segment_id"])
        if str(job_row["kind"]) != "intelligence":
            return [evidence_segment_id]
        paragraph = self._conn.execute(
            "SELECT paragraph_id FROM semantic_paragraph_checkpoints WHERE meeting_id = ? AND checkpoint_id = ?",
            (job_row["meeting_id"], evidence_segment_id),
        ).fetchone()
        if paragraph is None:
            return [evidence_segment_id]
        checkpoint_rows = self._conn.execute(
            "SELECT mapping.checkpoint_id FROM semantic_paragraph_checkpoints mapping "
            "JOIN transcript_segments segment ON segment.meeting_id = mapping.meeting_id "
            "AND segment.segment_id = mapping.checkpoint_id "
            "WHERE mapping.meeting_id = ? AND mapping.paragraph_id = ? "
            "AND segment.transcript_seq <= ? ORDER BY mapping.ordinal",
            (
                job_row["meeting_id"],
                paragraph["paragraph_id"],
                int(job_row["input_transcript_seq"]),
            ),
        ).fetchall()
        segment_ids = [str(row["checkpoint_id"]) for row in checkpoint_rows]
        if evidence_segment_id not in segment_ids:
            segment_ids.append(evidence_segment_id)
        return segment_ids

    def _sync_correction_status_for_job_locked(
        self,
        *,
        job_row: sqlite3.Row,
        status: str,
        now_ms: int,
        error_class: str | None = None,
    ) -> None:
        job_kind = str(job_row["kind"])
        if job_kind != "correction":
            return
        normalized_status = {
            "pending": "pending",
            "retry_wait": "pending",
            "running": "processing",
            "succeeded": ("failed_preserved_original"
                          if error_class == "correction_disabled_by_setting" else "succeeded"),
            "failed": "failed_preserved_original",
            "cancelled": "failed_preserved_original",
        }.get(status)
        if normalized_status is None:
            return
        segment_ids = self._job_evidence_segment_ids_locked(job_row)
        if status == "cancelled":
            active_rows = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
                "AND status IN ('pending', 'retry_wait', 'running')",
                (job_row["meeting_id"],),
            ).fetchall()
            active_segment_ids = {
                segment_id for row in active_rows
                for segment_id in self._job_evidence_segment_ids_locked(row)
            }
            segment_ids = [item for item in segment_ids if item not in active_segment_ids]
            if not segment_ids:
                return
        placeholders = ",".join("?" for _ in segment_ids)
        if normalized_status == "succeeded":
            # A job can succeed because its batch gate did not open, or because
            # another checkpoint in the same paragraph was corrected. Only
            # commit_transcript_revision/mark_correction_segments_no_change can
            # settle individual results. Never turn an unchecked/rejected
            # neighbour into a supposedly checked no_change result here.
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'pending', correction_updated_at_ms = ? "
                "WHERE meeting_id = ? AND segment_id IN (" + placeholders + ") "
                "AND correction_status = 'processing'",
                (now_ms, job_row["meeting_id"], *segment_ids),
            )
            self._settle_ended_correction_orphans_locked(str(job_row["meeting_id"]), now_ms)
            return
        terminal_guard = (
            " AND correction_status NOT IN ('changed', 'no_change')"
            if normalized_status in {"pending", "processing", "failed_preserved_original"}
            else ""
        )
        self._conn.execute(
            "UPDATE transcript_segments SET correction_status = ?, correction_error_class = ?, "
            "correction_updated_at_ms = ? WHERE meeting_id = ? AND segment_id IN ("
            + placeholders
            + ")"
            + terminal_guard,
            (
                normalized_status,
                _public_job_error_class(error_class) if normalized_status == "failed_preserved_original" else None,
                now_ms,
                job_row["meeting_id"],
                *segment_ids,
            ),
        )
        if normalized_status == "failed_preserved_original":
            self._settle_ended_correction_orphans_locked(str(job_row["meeting_id"]), now_ms)

    def claim_next_job(
        self,
        *,
        worker_id: str,
        lane: str,
        now_ms: int,
        lease_ms: int,
    ) -> dict[str, Any] | None:
        worker_id = _required(worker_id, "worker_id")
        lane = _required(lane, "lane")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")

        with self._write_transaction():
            self._recover_expired_leases_locked(now_ms)
            if lane in {"intelligence", "pi_deep", "discussion_state"}:
                # Intelligence work is useful only inside its bounded realtime
                # window. Do not replay an old backlog when a Provider is
                # configured hours later.
                # Backfill rows created before ``deadline_at_ms`` was added so
                # legacy pending work is subject to the same cancellation
                # barrier as newly committed finals.
                self._conn.execute(
                    "UPDATE jobs SET deadline_at_ms = created_at_ms + ? "
                    "WHERE kind = 'intelligence' AND deadline_at_ms IS NULL",
                    (INTELLIGENCE_REALTIME_BUDGET_MS,),
                )
                self._conn.execute(
                    "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                    "lease_until_ms = NULL, error_class = 'deadline_exceeded', "
                    "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
                    "WHERE kind = 'intelligence' "
                    "AND status IN ('pending', 'retry_wait') "
                    "AND deadline_at_ms IS NOT NULL AND deadline_at_ms <= ?",
                    (now_ms, now_ms, now_ms),
                )
            # Review derivations also carry a durable deadline.  Close rows
            # that expired while no consumer was available so a restart cannot
            # leave the meeting projection permanently in an active state.
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = 'deadline_exceeded', "
                "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
                "WHERE kind IN ('minutes', 'approach', 'index') "
                "AND status IN ('pending', 'retry_wait') "
                "AND error_class IS NOT 'ProviderRuntimeNotConfiguredDeferred' "
                "AND deadline_at_ms IS NOT NULL AND deadline_at_ms <= ?",
                (now_ms, now_ms, now_ms),
            )
            if lane == "discussion_state":
                kind = "intelligence"
                trigger_filter = "AND json_extract(request_context_json,'$.task_mode')='discussion_state'"
            elif lane == "pi_deep":
                kind = "intelligence"
                trigger_filter = (
                    "AND trigger_type IN ('task_due', 'user_request', 'answer_ready','discussion_update') "
                    "AND COALESCE(json_extract(request_context_json,'$.task_mode'),'')!='discussion_state'"
                )
            elif lane == "intelligence":
                kind = "intelligence"
                trigger_filter = (
                    "AND (trigger_type IS NULL OR trigger_type NOT IN "
                    "('task_due', 'user_request', 'answer_ready','discussion_update'))"
                )
            else:
                kind = lane
                trigger_filter = ""
            candidate = self._conn.execute(
                "SELECT id FROM jobs "
                "WHERE kind = ? "
                + trigger_filter + " "
                "AND status IN ('pending', 'retry_wait') "
                "AND next_attempt_at_ms <= ? "
                "AND (deadline_at_ms IS NULL OR deadline_at_ms > ? OR "
                "(kind IN ('minutes','approach') AND error_class='ProviderRuntimeNotConfiguredDeferred')) "
                "AND attempts < max_attempts "
                "ORDER BY priority DESC, next_attempt_at_ms, created_at_ms, id "
                "LIMIT 1",
                (kind, now_ms, now_ms),
            ).fetchone()
            if candidate is None:
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'running', attempts = attempts + 1, "
                "deadline_at_ms = CASE WHEN kind IN ('minutes','approach') AND error_class='ProviderRuntimeNotConfiguredDeferred' "
                "THEN ? ELSE deadline_at_ms END, "
                "lease_owner = ?, lease_until_ms = ?, error_class = NULL, "
                "job_started_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? "
                "AND status IN ('pending', 'retry_wait') "
                "AND next_attempt_at_ms <= ? "
                "AND attempts < max_attempts",
                (
                    now_ms + REVIEW_JOB_DEADLINE_MS,
                    worker_id,
                    now_ms + lease_ms,
                    now_ms,
                    now_ms,
                    candidate["id"],
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (candidate["id"],)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="running",
                now_ms=now_ms,
            )
            return self._job_dict(row)

    def enqueue_latest_intelligence(
        self,
        *,
        meeting_id: str,
        superseded_job_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Ensure stale realtime work is followed by one job over current evidence."""

        meeting_id = _required(meeting_id, "meeting_id")
        superseded_job_id = _required(superseded_job_id, "superseded_job_id")
        now_ms = max(0, int(now_ms))
        if self.semantic_projection_mode != "llm_first":
            return None
        with self._write_transaction():
            latest = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
                (meeting_id,),
            ).fetchone()
            if latest is None:
                return None
            paragraph = self._conn.execute(
                "SELECT paragraph.paragraph_id, paragraph.revision "
                "FROM semantic_paragraph_checkpoints mapping "
                "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
                "AND paragraph.paragraph_id = mapping.paragraph_id "
                "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
                (meeting_id, latest["segment_id"]),
            ).fetchone()
            if paragraph is None:
                return None
            existing = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
                "AND id != ? AND status IN ('pending', 'running', 'retry_wait') "
                "AND input_transcript_seq = ? AND input_version = ? "
                "AND evidence_segment_id = ? AND evidence_hash = ? "
                "ORDER BY created_at_ms DESC, id DESC LIMIT 1",
                (
                    meeting_id,
                    superseded_job_id,
                    int(latest["transcript_seq"]),
                    int(paragraph["revision"]),
                    str(latest["segment_id"]),
                    str(latest["evidence_hash"]),
                ),
            ).fetchone()
            if existing is not None:
                return self._job_dict(existing)
            job_id = _stable_id(
                "job",
                meeting_id,
                str(latest["segment_id"]),
                str(latest["evidence_hash"]),
                str(paragraph["revision"]),
                "intelligence-refresh",
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO jobs ("
                "id, meeting_id, kind, status, priority, input_transcript_seq, "
                "input_version, evidence_segment_id, evidence_hash, generation_id, "
                "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
                "deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, 'intelligence', 'pending', 110, ?, ?, ?, ?, NULL, ?, 0, 3, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    int(latest["transcript_seq"]),
                    int(paragraph["revision"]),
                    str(latest["segment_id"]),
                    str(latest["evidence_hash"]),
                    (
                        f"intelligence-refresh:{meeting_id}:{latest['segment_id']}:"
                        f"{latest['evidence_hash']}:{paragraph['revision']}"
                    ),
                    intelligence_next_attempt_at_ms(
                        now_ms=now_ms,
                        deadline_at_ms=intelligence_deadline_at_ms(now_ms),
                        debounce_ms=self.intelligence_debounce_ms,
                    ),
                    intelligence_deadline_at_ms(now_ms),
                    now_ms,
                    now_ms,
                    now_ms,
                ),
            )
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._job_dict(row) if row is not None else None

    def enqueue_due_coach_refresh(
        self,
        *,
        meeting_id: str,
        decision_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Enqueue one due coach item with or without newer transcript.

        The durable decision event is the work-item record. This method keeps
        the scheduler idempotent across ticks and process restarts, and never
        manufactures a new paragraph merely to satisfy a model request. The
        trigger reference sequence separates persisted task evidence from any
        genuinely newer transcript that may be evaluated by the worker.
        """
        meeting_id = _required(meeting_id, "meeting_id")
        decision_id = _required(decision_id, "decision_id")
        now_ms = max(0, int(now_ms))
        if self.semantic_projection_mode != "llm_first":
            return None
        with self._write_transaction():
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if meeting is None or meeting["state"] != "live":
                return None
            rows = self._conn.execute(
                "SELECT seq, payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' ORDER BY seq ASC",
                (meeting_id,),
            ).fetchall()
            target: dict[str, Any] | None = None
            superseded: set[str] = set()
            for row in rows:
                try:
                    payload = json.loads(row["payload_json"] or "{}")
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, Mapping):
                    continue
                decision = payload.get("coach_decision")
                if not isinstance(decision, Mapping):
                    continue
                current_id = str(decision.get("decision_id") or "").strip()
                previous_id = str(decision.get("supersedes_decision_id") or "").strip()
                if previous_id:
                    superseded.add(previous_id)
                if current_id != decision_id:
                    continue
                intervention = payload.get("coach_intervention")
                if not isinstance(intervention, Mapping):
                    continue
                target = {
                    "decision": dict(decision),
                    "intervention": dict(intervention),
                    "event_seq": int(row["seq"]),
                }
            if target is None or decision_id in superseded:
                return None
            decision = target["decision"]
            intervention = target["intervention"]
            if decision.get("status") != "intervention" or decision.get("lifecycle_action") != "retain":
                return None
            valid_until = intervention.get("valid_until_ms", decision.get("valid_until_ms"))
            if isinstance(valid_until, bool) or not isinstance(valid_until, int) or valid_until > now_ms:
                return None
            evidence_ids = tuple(
                str(item).strip()
                for item in intervention.get("evidence_segment_ids") or []
                if str(item).strip()
            )
            if not evidence_ids:
                return None
            placeholders = ",".join("?" for _ in evidence_ids)
            evidence = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id IN ("
                + placeholders + ") AND duplicate_of_segment_id IS NULL "
                "ORDER BY transcript_seq DESC LIMIT 1",
                (meeting_id, *evidence_ids),
            ).fetchone()
            if evidence is None:
                return None
            latest = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
                (meeting_id,),
            ).fetchone()
            anchor = (
                latest
                if latest is not None
                and int(latest["transcript_seq"] or 0) > int(evidence["transcript_seq"] or 0)
                else evidence
            )
            paragraph = self._conn.execute(
                "SELECT paragraph.paragraph_id, paragraph.revision "
                "FROM semantic_paragraph_checkpoints mapping "
                "JOIN semantic_paragraphs paragraph ON paragraph.meeting_id = mapping.meeting_id "
                "AND paragraph.paragraph_id = mapping.paragraph_id "
                "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
                (meeting_id, anchor["segment_id"]),
            ).fetchone()
            if paragraph is None:
                return None
            idempotency_key = (
                f"intelligence:task_due:{decision_id}:{anchor['segment_id']}:"
                f"{anchor['evidence_hash']}:{paragraph['revision']}"
            )
            existing = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
                "AND idempotency_key = ? LIMIT 1", (meeting_id, idempotency_key)
            ).fetchone()
            if existing is not None:
                return self._job_dict(existing)
            job_id = _stable_id("job", meeting_id, idempotency_key)
            self._conn.execute(
                "INSERT OR IGNORE INTO jobs ("
                "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
                "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, "
                "trigger_reference_seq, idempotency_key, attempts, "
                "max_attempts, next_attempt_at_ms, deadline_at_ms, final_committed_at_ms, "
                "created_at_ms, updated_at_ms"
                ") VALUES (?, ?, 'intelligence', 'pending', 105, ?, ?, ?, ?, NULL, "
                "'task_due', ?, ?, ?, 0, 3, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    int(anchor["transcript_seq"]),
                    int(paragraph["revision"]),
                    str(anchor["segment_id"]),
                    str(anchor["evidence_hash"]),
                    decision_id,
                    int(evidence["transcript_seq"]),
                    idempotency_key,
                    intelligence_next_attempt_at_ms(
                        now_ms=now_ms,
                        deadline_at_ms=intelligence_deadline_at_ms(now_ms),
                        debounce_ms=self.intelligence_debounce_ms,
                    ),
                    intelligence_deadline_at_ms(now_ms),
                    now_ms,
                    now_ms,
                    now_ms,
                ),
            )
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return self._job_dict(row) if row is not None else None

    def heartbeat_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        lease_ms: int,
    ) -> bool:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE jobs SET lease_until_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (now_ms + lease_ms, now_ms, job_id, worker_id, now_ms),
            )
        return result.rowcount == 1

    def complete_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        output: Mapping[str, Any] | list[Any] | str | int | float | bool | None,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'succeeded', output_json = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = NULL, "
                "completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (_json_dump(output), now_ms, now_ms, job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            correction_outcome = output.get("status") if isinstance(output, Mapping) else None
            correction_skipped = (
                row["kind"] == "correction"
                and isinstance(correction_outcome, Mapping)
                and correction_outcome.get("status") == "disabled_by_setting"
            )
            # Keep unchecked text provisional and record why no model was called.
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="succeeded",
                now_ms=now_ms,
                error_class="correction_disabled_by_setting" if correction_skipped else None,
            )
        return self._job_dict(row)

    def cancel_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        error_class: str = "evidence_superseded",
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _public_job_error_class(_required(error_class, "error_class"))
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = ?, completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (error_class, now_ms, now_ms, job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="cancelled",
                now_ms=now_ms,
                error_class=error_class,
            )
            if str(row["kind"]) == "answer" and error_class == "evidence_superseded":
                self._supersede_answer_drafts_locked(
                    job_ids=(str(row["id"]),),
                    replacement_job_id=None,
                    now_ms=now_ms,
                )
        return self._job_dict(row)

    def retry_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        next_attempt_at_ms: int,
        error_class: str,
        failure_output: Mapping[str, Any] | None = None,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        next_attempt_at_ms = max(now_ms, int(next_attempt_at_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            safe_output = (self._safe_state_failure_output(row, error_class, failure_output)
                if row is not None and row["attempts"] >= row["max_attempts"] else None)
            result = self._conn.execute(
                "UPDATE jobs SET "
                "status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'retry_wait' END, "
                "next_attempt_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = ?, completed_at_ms = CASE "
                "WHEN attempts >= max_attempts THEN ? ELSE NULL END, updated_at_ms = ?, "
                "output_json = COALESCE(?, output_json) "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (
                    next_attempt_at_ms,
                    error_class,
                    now_ms,
                    now_ms,
                    json.dumps(safe_output, ensure_ascii=False) if safe_output is not None else None,
                    job_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status=str(row["status"]),
                now_ms=now_ms,
                error_class=row["error_class"],
            )
            self._reject_failed_suggestion_drafts_locked(job_row=row, now_ms=now_ms)
        return self._job_dict(row)

    @staticmethod
    def _safe_state_failure_output(row, error_class: str, failure_output: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if row is None or row["kind"] != "intelligence":
            return None
        context = json.loads(row["request_context_json"] or "{}")
        if context.get("task_mode") != "discussion_state":
            return None
        safe = sanitize_state_failure_output(failure_output)
        if safe is None:
            return None
        category = safe["failure_diagnostics"]["category"]
        if error_class.startswith("intelligence_validation_"):
            return safe if error_class == "intelligence_validation_" + category else None
        return safe if category == "unclassified" else None

    def defer_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        next_attempt_at_ms: int,
        error_class: str,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _public_job_error_class(_required(error_class, "error_class"))
        now_ms = max(0, int(now_ms))
        next_attempt_at_ms = max(now_ms, int(next_attempt_at_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            result = self._conn.execute(
                "UPDATE jobs SET status = 'retry_wait', "
                "attempts = CASE WHEN attempts > 0 THEN attempts - 1 ELSE 0 END, "
                "next_attempt_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = ?, completed_at_ms = NULL, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (
                    next_attempt_at_ms,
                    error_class,
                    now_ms,
                    job_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status=str(row["status"]),
                now_ms=now_ms,
                error_class=row["error_class"],
            )
        return self._job_dict(row)

    def fail_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
        error_class: str,
        failure_output: Mapping[str, Any] | None = None,
        expected_attempt: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if not self._job_attempt_matches_locked(job_id, expected_attempt):
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            safe_output = self._safe_state_failure_output(row, error_class, failure_output)
            result = self._conn.execute(
                "UPDATE jobs SET status = 'failed', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = ?, completed_at_ms = ?, "
                "updated_at_ms = ?, output_json = COALESCE(?, output_json) WHERE id = ? AND status = 'running' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (error_class, now_ms, now_ms, json.dumps(safe_output, ensure_ascii=False) if safe_output is not None else None,
                 job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            self._sync_correction_status_for_job_locked(
                job_row=row,
                status="failed",
                now_ms=now_ms,
                error_class=error_class,
            )
            self._reject_failed_suggestion_drafts_locked(job_row=row, now_ms=now_ms)
        return self._job_dict(row)

    def _job_attempt_matches_locked(self, job_id: str, expected_attempt: int | None) -> bool:
        if expected_attempt is None:
            return True
        if type(expected_attempt) is not int or expected_attempt < 1:
            return False
        row = self._conn.execute("SELECT attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return row is not None and int(row["attempts"]) == expected_attempt

    def recover_expired_leases(self, *, now_ms: int) -> int:
        with self._write_transaction():
            return self._recover_expired_leases_locked(max(0, int(now_ms)))

    def _assert_job_lease_locked(
        self,
        *,
        job_id: str,
        lease_owner: str | None,
        now_ms: int,
    ) -> None:
        row = self._conn.execute(
            "SELECT status, lease_owner, lease_until_ms FROM jobs WHERE id = ?",
            (_required(job_id, "job_id"),),
        ).fetchone()
        if (
            row is None
            or row["status"] != "running"
            or row["lease_owner"] != str(lease_owner or "").strip()
            or int(row["lease_until_ms"] or 0) <= max(0, int(now_ms))
        ):
            raise JobLeaseLostError(f"job lease is no longer active: {job_id}")

    def _recover_expired_leases_locked(self, now_ms: int) -> int:
        expired_jobs = self._conn.execute(
            "SELECT id FROM jobs WHERE status = 'running' AND lease_until_ms <= ?",
            (now_ms,),
        ).fetchall()
        result = self._conn.execute(
            "UPDATE jobs SET "
            "status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'retry_wait' END, "
            "next_attempt_at_ms = CASE WHEN attempts >= max_attempts "
            "THEN next_attempt_at_ms ELSE ? END, "
            "lease_owner = NULL, lease_until_ms = NULL, error_class = 'lease_expired', "
            "completed_at_ms = CASE WHEN attempts >= max_attempts THEN ? ELSE NULL END, "
            "updated_at_ms = ? "
            "WHERE status = 'running' AND lease_until_ms <= ?",
            (now_ms, now_ms, now_ms, now_ms),
        )
        for expired_job in expired_jobs:
            job_row = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ?",
                (expired_job["id"],),
            ).fetchone()
            if job_row is not None:
                self._sync_correction_status_for_job_locked(
                    job_row=job_row,
                    status=str(job_row["status"]),
                    now_ms=now_ms,
                    error_class=job_row["error_class"],
                )
                self._reject_failed_suggestion_drafts_locked(job_row=job_row, now_ms=now_ms)
        return int(result.rowcount)

    def _reject_failed_suggestion_drafts_locked(
        self,
        *,
        job_row: sqlite3.Row | None,
        now_ms: int,
    ) -> None:
        if (
            job_row is None
            or job_row["kind"] not in {"suggestion", "answer"}
            or job_row["status"] != "failed"
        ):
            return
        draft_rows = self._conn.execute(
            "SELECT * FROM suggestions WHERE job_id = ? AND status = 'draft' ORDER BY created_at_ms, suggestion_id",
            (job_row["id"],),
        ).fetchall()
        for draft_row in draft_rows:
            suggestion_id = str(draft_row["suggestion_id"])
            error_class = _public_job_error_class(job_row["error_class"])
            updated = self._conn.execute(
                "UPDATE suggestions SET status = 'rejected', error_class = ?, updated_at_ms = ? "
                "WHERE suggestion_id = ? AND job_id = ? AND status = 'draft'",
                (error_class, now_ms, suggestion_id, job_row["id"]),
            )
            if updated.rowcount != 1:
                continue
            rejected_row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
            rejected = self._suggestion_dict(rejected_row)
            self._append_event_locked(
                meeting_id=str(rejected_row["meeting_id"]),
                event_type="suggestion.rejected",
                aggregate_type="suggestion",
                aggregate_id=suggestion_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"suggestion.rejected:{suggestion_id}:{job_row['id']}",
                payload={
                    **rejected,
                    "error_class": error_class,
                },
                correlation_id=str(rejected_row["generation_id"]),
                causation_id=str(job_row["id"]),
            )

    def _supersede_answer_drafts_locked(
        self,
        *,
        job_ids: Sequence[str],
        replacement_job_id: str | None,
        now_ms: int,
    ) -> None:
        for job_id in job_ids:
            draft_rows = self._conn.execute(
                "SELECT * FROM suggestions WHERE job_id = ? AND kind = 'answer' "
                "AND status = 'draft' ORDER BY created_at_ms, suggestion_id",
                (job_id,),
            ).fetchall()
            for draft_row in draft_rows:
                suggestion_id = str(draft_row["suggestion_id"])
                changed = self._conn.execute(
                    "UPDATE suggestions SET status = 'superseded', updated_at_ms = ? "
                    "WHERE suggestion_id = ? AND status = 'draft'",
                    (now_ms, suggestion_id),
                )
                if changed.rowcount != 1:
                    continue
                updated_row = self._conn.execute(
                    "SELECT * FROM suggestions WHERE suggestion_id = ?",
                    (suggestion_id,),
                ).fetchone()
                updated = self._suggestion_dict(updated_row)
                self._append_event_locked(
                    meeting_id=str(updated_row["meeting_id"]),
                    event_type="suggestion.superseded",
                    aggregate_type="suggestion",
                    aggregate_id=suggestion_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=(
                        f"suggestion.superseded:{suggestion_id}:"
                        f"{replacement_job_id or 'newer_answer'}"
                    ),
                    payload={
                        **updated,
                        "replacement_job_id": replacement_job_id,
                    },
                    correlation_id=str(updated_row["generation_id"]),
                    causation_id=replacement_job_id or job_id,
                )

    def supersede_queued_answer_jobs(
        self,
        *,
        meeting_id: str,
        replacement_job_id: str,
        now_ms: int,
    ) -> int:
        """Cancel older queued answers once a newer remote question is confirmed."""

        meeting_id = _required(meeting_id, "meeting_id")
        replacement_job_id = _required(replacement_job_id, "replacement_job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT id FROM jobs WHERE meeting_id = ? AND kind = 'answer' "
                "AND id != ? AND status IN ('pending', 'retry_wait') "
                "ORDER BY created_at_ms, id",
                (meeting_id, replacement_job_id),
            ).fetchall()
            job_ids = tuple(str(row["id"]) for row in rows)
            if not job_ids:
                return 0
            placeholders = ",".join("?" for _ in job_ids)
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', error_class = 'evidence_superseded', "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id IN ("
                + placeholders
                + ") AND status IN ('pending', 'retry_wait')",
                (now_ms, now_ms, *job_ids),
            )
            self._supersede_answer_drafts_locked(
                job_ids=job_ids,
                replacement_job_id=replacement_job_id,
                now_ms=now_ms,
            )
        return len(job_ids)

    def get_coach_input_context(self, meeting_id: str, scene: str = "general") -> dict[str, Any]:
        from .user_memory import capture_input_context, memory_context

        with self._write_transaction():
            return {"input_context": capture_input_context(self._conn, meeting_id, scene),
                    "user_memory": memory_context(self._conn, meeting_id, scene)}

    def bind_answer_context_evidence(
        self,
        *,
        suggestion_id: str,
        segments: Sequence[Mapping[str, Any]] | None = None,
        now_ms: int,
        expected_job_id: str,
        expected_lease_owner: str,
        supersedes_suggestion_id: str | None = None,
        source_evidence: Sequence[Mapping[str, Any]] = (),
        input_context: Mapping[str, Any] | None = None,
        memory_scene: str = "general",
    ) -> dict[str, Any]:
        """Persist every source version used by a fast answer before the call."""

        if segments is not None and (isinstance(segments, (str, bytes)) or len(segments) > 16):
            raise ValueError("answer context must contain at most 16 segments")
        if isinstance(source_evidence, (str, bytes)) or len(source_evidence) > 6 or sum(len(str(item.get("quote") or "")) for item in source_evidence) > 3_600:
            raise ValueError("answer document evidence exceeds its bounded context")
        with self._write_transaction():
            from .user_memory import capture_input_context, input_context_state, memory_context

            self._assert_job_lease_locked(
                job_id=expected_job_id, lease_owner=expected_lease_owner, now_ms=now_ms,
            )
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,),
            ).fetchone()
            if row is None or row["kind"] != "answer" or row["status"] != "draft" or row["job_id"] != expected_job_id:
                raise StaleEvidenceError("answer draft no longer accepts context bindings")
            if source_evidence and source_evidence_state(self._conn, row["meeting_id"], source_evidence) != "valid":
                raise StaleEvidenceError("answer document source changed before binding")
            binding = dict(input_context) if input_context is not None else capture_input_context(self._conn, row["meeting_id"], memory_scene)
            if input_context_state(self._conn, row["meeting_id"], binding) != "valid":
                raise StaleEvidenceError("answer project state or memory changed before binding")
            memory = memory_context(self._conn, row["meeting_id"], binding["memory_scene"])
            if segments is None:
                # Select by the question anchor before limiting, and bind in
                # the same transaction. Later transcript must not push the
                # original context out of a snapshot tail or race this read.
                sources = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? AND transcript_seq <= ? "
                    "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 12",
                    (row["meeting_id"], row["evidence_transcript_seq"]),
                ).fetchall()
                segments = [self._segment_dict(source) for source in reversed(sources)]
            if not any(item.get("segment_id") == row["evidence_segment_id"] for item in segments):
                raise ValueError("answer context must include its question anchor")
            bindings: list[dict[str, Any]] = []
            seen: set[str] = set()
            for segment in segments:
                segment_id = _required(segment.get("segment_id"), "segment_id")
                if segment_id in seen:
                    raise ValueError("answer context segment ids must be unique")
                seen.add(segment_id)
                evidence_hash = _required(segment.get("evidence_hash"), "evidence_hash")
                current = self._conn.execute(
                    "SELECT evidence_hash, revision FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (row["meeting_id"], segment_id),
                ).fetchone()
                if current is None or current["evidence_hash"] != evidence_hash or int(current["revision"]) != int(segment.get("revision") or 1):
                    raise StaleEvidenceError("answer context changed before binding")
                bindings.append({"segment_id": segment_id, "evidence_hash": evidence_hash, "revision": int(current["revision"])})
            if supersedes_suggestion_id:
                previous = self._conn.execute(
                    "SELECT 1 FROM suggestions WHERE suggestion_id = ? AND meeting_id = ? AND kind = 'answer'",
                    (supersedes_suggestion_id, row["meeting_id"]),
                ).fetchone()
                if previous is None:
                    raise ValueError("revised answer must refer to an answer in the same meeting")
            self._conn.execute(
                "UPDATE suggestions SET context_evidence_json = ?, source_evidence_json = ?, input_context_json = ?, supersedes_suggestion_id = ?, updated_at_ms = ? WHERE suggestion_id = ?",
                (json.dumps(bindings, ensure_ascii=False), json.dumps(list(source_evidence), ensure_ascii=False), json.dumps(binding, ensure_ascii=False), supersedes_suggestion_id, now_ms, suggestion_id),
            )
            return {**self._suggestion_dict(self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,),
            ).fetchone()), "context_segments": list(segments), "user_memory": memory}

    def commit_transcript_revision(
        self,
        *,
        meeting_id: str,
        segment_id: str,
        expected_evidence_hash: str,
        corrected_text: str,
        revision_id: str,
        now_ms: int,
        correlation_id: str | None = None,
        causation_id: str | None = None,
        evidence_remap_reason: str | None = None,
    ) -> dict[str, Any] | None:
        """Atomically replace canonical text and append its revision outbox event."""

        meeting_id = _required(meeting_id, "meeting_id")
        segment_id = _required(segment_id, "segment_id")
        expected_evidence_hash = _required(
            expected_evidence_hash,
            "expected_evidence_hash",
        )
        corrected_text = _required(corrected_text, "corrected_text")
        revision_id = _required(revision_id, "revision_id")
        if evidence_remap_reason is not None:
            evidence_remap_reason = _required(
                evidence_remap_reason,
                "evidence_remap_reason",
            )
        now_ms = max(0, int(now_ms))
        idempotency_key = f"transcript.revision:{revision_id}"

        with self._write_transaction():
            existing_event = self._conn.execute(
                "SELECT aggregate_id, payload_json FROM meeting_events "
                "WHERE meeting_id = ? AND idempotency_key = ?",
                (meeting_id, idempotency_key),
            ).fetchone()
            if existing_event is not None:
                existing_payload = json.loads(existing_event["payload_json"] or "{}")
                if (
                    str(existing_event["aggregate_id"]) != segment_id
                    or str(existing_payload.get("previous_evidence_hash") or "") != expected_evidence_hash
                    or str(existing_payload.get("corrected_text") or "") != corrected_text
                ):
                    raise TranscriptRevisionIdentityConflict(
                        "transcript revision idempotency key conflicts with its evidence version"
                    )
                row = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (meeting_id, segment_id),
                ).fetchone()
                return self._segment_dict(row) if row is not None else None

            row = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (meeting_id, segment_id),
            ).fetchone()
            if row is None or row["evidence_hash"] != expected_evidence_hash:
                return None
            original_text = str(row["normalized_text"])
            if original_text == corrected_text:
                return self._segment_dict(row)
            new_evidence_hash = transcript_evidence_hash(segment_id, corrected_text)
            refresh_required = transcript_revision_requires_refresh(original_text, corrected_text)
            latest_answer = self._conn.execute(
                "SELECT suggestion_id FROM suggestions WHERE meeting_id = ? AND kind = 'answer' "
                "AND status IN ('draft', 'committed') ORDER BY evidence_transcript_seq DESC, created_at_ms DESC LIMIT 1",
                (meeting_id,),
            ).fetchone()

            result = self._conn.execute(
                "UPDATE transcript_segments SET normalized_text = ?, evidence_hash = ?, "
                "revision = revision + 1, correction_status = 'changed', "
                "correction_before_text = ?, correction_after_text = ?, "
                "correction_error_class = NULL, correction_updated_at_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND segment_id = ? "
                "AND evidence_hash = ? AND revision = ?",
                (
                    corrected_text,
                    new_evidence_hash,
                    original_text,
                    corrected_text,
                    now_ms,
                    now_ms,
                    meeting_id,
                    segment_id,
                    expected_evidence_hash,
                    int(row["revision"]),
                ),
            )
            if result.rowcount != 1:
                return None
            updated_row = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (meeting_id, segment_id),
            ).fetchone()
            updated = self._segment_dict(updated_row)
            self._observe_discussion_revision_locked(meeting_id, segment_id, now_ms)
            if refresh_required:
                self._invalidate_review_sources_locked(
                    meeting_id=meeting_id, now_ms=now_ms, source_id=revision_id,
                )
            self._conn.execute(
                "UPDATE asr_checkpoints SET normalized_text = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND checkpoint_id = ?",
                (corrected_text, now_ms, meeting_id, segment_id),
            )
            paragraph_rows = self._conn.execute(
                "SELECT paragraph_id FROM semantic_paragraph_checkpoints WHERE meeting_id = ? AND checkpoint_id = ?",
                (meeting_id, segment_id),
            ).fetchall()
            for paragraph_row in paragraph_rows:
                self._rebuild_semantic_paragraph_locked(
                    meeting_id=meeting_id,
                    paragraph_id=str(paragraph_row["paragraph_id"]),
                    now_ms=now_ms,
                )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="transcript.segment.revised",
                aggregate_type="transcript_segment",
                aggregate_id=segment_id,
                occurred_at_ms=now_ms,
                idempotency_key=idempotency_key,
                payload={
                    **updated,
                    "original_text": original_text,
                    "corrected_text": corrected_text,
                    "revision_id": revision_id,
                    "previous_evidence_hash": expected_evidence_hash,
                    "refresh_required": refresh_required,
                },
                correlation_id=correlation_id,
                causation_id=causation_id,
            )

            suggestion_rows = self._conn.execute(
                "SELECT * FROM suggestions WHERE meeting_id = ? "
                "AND ((evidence_segment_id = ? AND evidence_hash = ?) OR EXISTS ("
                "SELECT 1 FROM json_each(suggestions.context_evidence_json) AS binding "
                "WHERE json_extract(binding.value, '$.segment_id') = ? "
                "AND json_extract(binding.value, '$.evidence_hash') = ?)) "
                "AND status IN ('draft', 'committed')",
                (meeting_id, segment_id, expected_evidence_hash, segment_id, expected_evidence_hash),
            ).fetchall()
            for suggestion_row in suggestion_rows:
                suggestion_id = str(suggestion_row["suggestion_id"])
                can_remap = not refresh_required and evidence_remap_reason is not None and suggestion_row["status"] == "committed"
                if can_remap:
                    bindings = json.loads(suggestion_row["context_evidence_json"] or "[]")
                    for binding in bindings:
                        if binding.get("segment_id") == segment_id:
                            binding.update(evidence_hash=new_evidence_hash, revision=int(updated["revision"]))
                    is_anchor = suggestion_row["evidence_segment_id"] == segment_id
                    self._conn.execute(
                        "UPDATE suggestions SET evidence_hash = ?, state_revision = ?, context_evidence_json = ?, "
                        "updated_at_ms = ? WHERE suggestion_id = ?",
                        (
                            new_evidence_hash if is_anchor else suggestion_row["evidence_hash"],
                            int(updated["revision"]) if is_anchor else int(suggestion_row["state_revision"]),
                            json.dumps(bindings, ensure_ascii=False), now_ms, suggestion_id,
                        ),
                    )
                    if suggestion_row["kind"] == "answer":
                        # Unstarted Deep work may reuse meaning-preserved
                        # text, but must carry the current anchor/paragraph
                        # versions when it eventually builds its request.
                        self._conn.execute(
                            "UPDATE jobs SET evidence_hash = (SELECT evidence_hash FROM transcript_segments "
                            "WHERE meeting_id = jobs.meeting_id AND segment_id = jobs.evidence_segment_id), "
                            "input_version = COALESCE((SELECT p.revision FROM semantic_paragraph_checkpoints c "
                            "JOIN semantic_paragraphs p ON p.meeting_id = c.meeting_id AND p.paragraph_id = c.paragraph_id "
                            "WHERE c.meeting_id = jobs.meeting_id AND c.checkpoint_id = jobs.evidence_segment_id), input_version), "
                            "updated_at_ms = ? WHERE meeting_id = ? AND kind = 'intelligence' AND work_item_id = ? "
                            "AND status IN ('pending', 'retry_wait')",
                            (now_ms, meeting_id, suggestion_id),
                        )
                    relation_event = "suggestion.evidence.remapped"
                else:
                    self._conn.execute(
                        "UPDATE suggestions SET status = 'superseded', error_class = 'transcript_revised', updated_at_ms = ? WHERE suggestion_id = ?",
                        (now_ms, suggestion_id),
                    )
                    relation_event = "suggestion.superseded"
                relation_row = self._conn.execute(
                    "SELECT * FROM suggestions WHERE suggestion_id = ?",
                    (suggestion_id,),
                ).fetchone()
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=relation_event,
                    aggregate_type="suggestion",
                    aggregate_id=suggestion_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"{relation_event}:{suggestion_id}:{revision_id}",
                    payload={
                        **self._suggestion_dict(relation_row),
                        "previous_evidence_hash": expected_evidence_hash,
                        "evidence_remap_reason": evidence_remap_reason,
                        "revised_segment_id": segment_id,
                        "refresh_required": refresh_required,
                    },
                    correlation_id=correlation_id,
                    causation_id=revision_id,
                )

            # Cancel old fast/deep generations immediately, including those
            # whose question anchor is unchanged but whose earlier context is
            # revised. A late Provider response cannot cross the lease barrier.
            affected_answers = [item for item in suggestion_rows if item["kind"] == "answer"]
            invalidated_answers = [
                item for item in affected_answers
                if refresh_required or evidence_remap_reason is None or item["status"] == "draft"
            ]
            for answer in invalidated_answers:
                self._conn.execute(
                    "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, lease_until_ms = NULL, "
                    "error_class = 'evidence_superseded', completed_at_ms = ?, updated_at_ms = ? "
                    "WHERE meeting_id = ? AND status IN ('pending', 'retry_wait', 'running') "
                    "AND (id = ? OR (kind = 'intelligence' AND work_item_id = ?))",
                    (now_ms, now_ms, meeting_id, answer["job_id"], answer["suggestion_id"]),
                )
            newest_affected = next((
                item for item in invalidated_answers
                if latest_answer is not None and item["suggestion_id"] == latest_answer["suggestion_id"]
            ), None)
            if newest_affected is not None:
                self._enqueue_revised_answer_locked(
                    answer=newest_affected, revision_id=revision_id, now_ms=now_ms,
                )

            # A correction can arrive after enqueue/claim but before the
            # first draft exists. Replace those old-anchor jobs too, otherwise
            # their initial evidence check fails permanently with no answer.
            unbound_answer_jobs = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'answer' "
                "AND evidence_segment_id = ? AND evidence_hash = ? "
                "AND status IN ('pending', 'retry_wait', 'running') "
                "AND NOT EXISTS (SELECT 1 FROM suggestions WHERE suggestions.job_id = jobs.id)",
                (meeting_id, segment_id, expected_evidence_hash),
            ).fetchall()
            for answer_job in unbound_answer_jobs:
                self._conn.execute(
                    "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, lease_until_ms = NULL, "
                    "error_class = 'evidence_superseded', completed_at_ms = ?, updated_at_ms = ? WHERE id = ?",
                    (now_ms, now_ms, answer_job["id"]),
                )
            if unbound_answer_jobs:
                newest_unbound = max(unbound_answer_jobs, key=lambda item: (int(item["input_transcript_seq"]), int(item["created_at_ms"])))
                self._enqueue_revised_answer_locked(
                    answer={
                        "meeting_id": meeting_id,
                        "evidence_segment_id": segment_id,
                        "suggestion_id": newest_unbound["work_item_id"],
                        "job_id": newest_unbound["id"],
                    },
                    revision_id=revision_id, now_ms=now_ms,
                )

            active_suggestion_jobs = self._conn.execute(
                "SELECT id FROM jobs WHERE meeting_id = ? AND kind = 'suggestion' "
                "AND evidence_segment_id = ? AND evidence_hash = ? "
                "AND status IN ('pending', 'retry_wait', 'running')",
                (meeting_id, segment_id, expected_evidence_hash),
            ).fetchall()
            if active_suggestion_jobs:
                self._conn.execute(
                    "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                    "lease_until_ms = NULL, error_class = 'evidence_superseded', "
                    "completed_at_ms = ?, updated_at_ms = ? "
                    "WHERE meeting_id = ? AND kind = 'suggestion' "
                    "AND evidence_segment_id = ? AND evidence_hash = ? "
                    "AND status IN ('pending', 'retry_wait', 'running')",
                    (
                        now_ms,
                        now_ms,
                        meeting_id,
                        segment_id,
                        expected_evidence_hash,
                    ),
                )
                has_remapped_commit = any(
                    not refresh_required and evidence_remap_reason is not None and row["status"] == "committed" for row in suggestion_rows
                )
                if not has_remapped_commit:
                    replacement_job_id = _stable_id("job", meeting_id, revision_id, "suggestion")
                    self._conn.execute(
                        "INSERT OR IGNORE INTO jobs ("
                        "id, meeting_id, kind, status, priority, input_transcript_seq, "
                        "input_version, evidence_segment_id, evidence_hash, generation_id, "
                        "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
                        "created_at_ms, updated_at_ms"
                        ") VALUES (?, ?, 'suggestion', 'pending', 90, ?, ?, ?, ?, ?, ?, 0, 3, ?, ?, ?)",
                        (
                            replacement_job_id,
                            meeting_id,
                            int(updated["transcript_seq"]),
                            int(updated["revision"]),
                            segment_id,
                            new_evidence_hash,
                            f"suggestion:{meeting_id}:{revision_id}",
                            f"suggestion:{meeting_id}:revision:{revision_id}",
                            now_ms,
                            now_ms,
                            now_ms,
                        ),
                    )
            self._update_meeting_state_locked(
                meeting_id=meeting_id,
                segments=[updated],
                now_ms=now_ms,
                causation_id=revision_id,
            )
        return updated

    def _enqueue_revised_answer_locked(self, *, answer: Mapping[str, Any] | sqlite3.Row, revision_id: str, now_ms: int) -> None:
        meeting_id = str(answer["meeting_id"])
        meeting = self._conn.execute("SELECT state FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if meeting is None or meeting["state"] != "live":
            return
        anchor = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
            (meeting_id, answer["evidence_segment_id"]),
        ).fetchone()
        if anchor is None:
            return
        newer_job = self._conn.execute(
            "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'answer' "
            "AND input_transcript_seq > ? AND status IN ('pending', 'retry_wait', 'running') LIMIT 1",
            (meeting_id, anchor["transcript_seq"]),
        ).fetchone()
        if newer_job is not None:
            return
        old_job = self._conn.execute("SELECT trigger_type FROM jobs WHERE id = ?", (answer["job_id"],)).fetchone()
        is_discussion = old_job is not None and old_job["trigger_type"] in {"discussion", "transcript_revision_discussion"}
        trigger_type = "transcript_revision_discussion" if is_discussion else "transcript_revision"
        previous_answer_id = str(answer["suggestion_id"] or "").strip() or None
        source_identity = previous_answer_id or str(answer["job_id"])
        job_id = _stable_id("job", meeting_id, source_identity, revision_id, "answer")
        self._conn.execute(
            "INSERT OR IGNORE INTO jobs (id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
            "evidence_segment_id, evidence_hash, generation_id, trigger_type, work_item_id, idempotency_key, "
            "attempts, max_attempts, next_attempt_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, 'answer', 'pending', 140, ?, ?, ?, ?, ?, ?, ?, ?, 0, 3, ?, ?, ?, ?)",
            (
                job_id, meeting_id, int(anchor["transcript_seq"]), int(anchor["revision"]),
                str(anchor["segment_id"]), str(anchor["evidence_hash"]), f"answer-revision:{job_id}", trigger_type,
                previous_answer_id, f"answer:revision:{source_identity}:{revision_id}",
                now_ms, now_ms, now_ms, now_ms,
            ),
        )

    def _settle_ended_correction_orphans_locked(self, meeting_id: str, now_ms: int) -> None:
        """Settle unchecked segments conservatively after all work is terminal."""
        eligible = self._conn.execute(
            "SELECT 1 FROM meetings WHERE id = ? AND state = 'ended' "
            "AND NOT EXISTS (SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
            "AND status IN ('pending', 'retry_wait', 'running'))",
            (meeting_id, meeting_id),
        ).fetchone()
        if eligible is not None:
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'failed_preserved_original', "
                "correction_error_class = 'correction_not_evaluated', correction_updated_at_ms = ? "
                "WHERE meeting_id = ? AND correction_status IN ('pending', 'processing')",
                (now_ms, meeting_id),
            )

    def _latest_active_coach_intervention_decision_locked(
        self,
        meeting_id: str,
        *,
        excluding_decision_id: str,
    ) -> dict[str, Any] | None:
        rows = self._conn.execute(
            "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
            "AND type = 'meeting.intelligence.applied' ORDER BY seq DESC LIMIT 64",
            (meeting_id,),
        ).fetchall()
        superseded_decision_ids: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload_json"] or "{}")
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping):
                continue
            if coach_decision_replaces_prior_intervention(payload, decision):
                superseded_id = str(
                    decision.get("supersedes_decision_id") or ""
                ).strip()
                if superseded_id:
                    superseded_decision_ids.add(superseded_id)
            decision_id = str(decision.get("decision_id") or "").strip()
            intervention = payload.get("coach_intervention")
            if (
                decision_id
                and decision_id != excluding_decision_id
                and decision_id not in superseded_decision_ids
                and isinstance(intervention, Mapping)
                and str(decision.get("status") or "") == "intervention"
                and str(decision.get("lifecycle_action") or "") == "retain"
            ):
                return dict(decision)
        return None

    def apply_intelligence_response(
        self,
        *,
        meeting_id: str,
        job_id: str,
        response: Mapping[str, Any],
        now_ms: int,
        event_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Apply one validated LLM-first response exactly once.

        The response has already passed the provider-facing schema parser. This
        method repeats the evidence check against SQLite because the transcript
        may have changed while the remote request was in flight.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        if not isinstance(response, Mapping):
            raise IntelligenceProjectionError("intelligence response must be an object")
        now_ms = max(0, int(now_ms))
        applied_event_context = _intelligence_event_context(event_context)
        is_local_reflex = applied_event_context["source"] == "local_reflex"
        response_event_key = f"meeting.intelligence.applied:{job_id}"
        state_projection = None
        current_attention = None
        current_need = None
        raw_revisions = response.get("paragraph_revisions") or []
        raw_changes = response.get("state_changes") or []
        raw_topic = response.get("topic_update")
        raw_follow_up = response.get("follow_up")
        raw_coach_intervention = response.get("coach_intervention")
        raw_coach_decision = response.get("coach_decision")
        document_sources = response.get("source_evidence") or []
        input_binding = response.get("input_context") or {}
        if not isinstance(input_binding, Mapping):
            raise IntelligenceProjectionError("coach input context must be an object")
        if not isinstance(document_sources, list) or len(document_sources) > 6 or any(not isinstance(item, Mapping) or item.get("source_type") not in {"document", "meeting_attachment"} for item in document_sources):
            raise IntelligenceProjectionError("coach document sources must be a bounded typed array")
        if not isinstance(raw_revisions, list) or not isinstance(raw_changes, list):
            raise IntelligenceProjectionError("intelligence response arrays are invalid")
        if raw_coach_intervention is not None and not isinstance(raw_coach_intervention, Mapping):
            raise IntelligenceProjectionError("coach intervention must be an object or null")
        if raw_coach_decision is not None and not isinstance(raw_coach_decision, Mapping):
            raise IntelligenceProjectionError("coach decision must be an object or null")
        if is_local_reflex:
            if raw_revisions or raw_changes or raw_topic is not None or raw_follow_up is not None:
                raise IntelligenceProjectionError(
                    "local_reflex may only project a coach decision and intervention"
                )
            if not isinstance(raw_coach_decision, Mapping):
                raise IntelligenceProjectionError("local_reflex requires a coach decision")
            _require_local_reflex_provenance(raw_coach_decision, field="coach decision")
            local_reflex_kind = str(
                raw_coach_decision.get("local_reflex_kind") or ""
            ).strip()
            if local_reflex_kind != applied_event_context["local_reflex_kind"]:
                raise IntelligenceProjectionError(
                    "local_reflex decision kind does not match its event context"
                )
            if isinstance(raw_coach_intervention, Mapping):
                _require_local_reflex_provenance(
                    raw_coach_intervention,
                    field="coach intervention",
                )
                intervention_kind = str(
                    raw_coach_intervention.get("local_reflex_kind") or ""
                ).strip()
                event_type = str(
                    raw_coach_intervention.get("event_type") or ""
                ).strip()
                if (
                    intervention_kind != local_reflex_kind
                    or _LOCAL_REFLEX_EVENT_TYPES.get(intervention_kind) != event_type
                ):
                    raise IntelligenceProjectionError(
                        "local_reflex kind and coach event type do not match"
                    )
                valid_until_ms = _timing_ms(raw_coach_intervention.get("valid_until_ms"))
                if valid_until_ms is None or valid_until_ms <= now_ms:
                    raise IntelligenceProjectionError(
                        "local_reflex intervention must have a future valid_until_ms"
                    )
                decision_valid_until_ms = _timing_ms(
                    raw_coach_decision.get("valid_until_ms")
                )
                if decision_valid_until_ms != valid_until_ms:
                    raise IntelligenceProjectionError(
                        "local_reflex decision and intervention validity must match"
                    )
        if self.semantic_projection_mode == "llm_first" and raw_revisions:
            raise IntelligenceProjectionError(
                "transcript revisions must be applied by the independent correction lane"
            )

        def suppress_late_coach_intervention(observed_ms: int) -> bool:
            """Turn an intervention that crossed the soft cutoff into silence."""

            nonlocal raw_coach_intervention, raw_coach_decision
            if not isinstance(raw_coach_decision, Mapping):
                return False
            if str(raw_coach_decision.get("status") or "") != "intervention":
                return False
            if (
                str(raw_coach_decision.get("runtime_used") or "").strip().lower()
                == "local_reflex"
                and raw_coach_decision.get("fallback_error_code")
            ):
                # A deterministic fallback is generated after the failed Pi
                # attempt and is still useful to the user. The Provider result
                # remains recorded as failed; only this local card is exempt
                # from the late-Pi suppression barrier.
                return False
            soft_deadline = _timing_ms(raw_coach_decision.get("soft_deadline_at_ms"))
            if soft_deadline is None or int(observed_ms) < soft_deadline:
                return False
            frozen_at_ms = _timing_ms(raw_coach_decision.get("frozen_at_ms"))
            origin_ms = frozen_at_ms if frozen_at_ms is not None else soft_deadline - COACH_SOFT_DELIVERY_CUTOFF_MS
            raw_coach_intervention = None
            raw_coach_decision = {
                **dict(raw_coach_decision),
                "status": "timed_out",
                "status_reason": "soft_deadline_exceeded",
                "decision_reason": "本轮未在实时窗口内形成可验证建议，已停止等待；迟到结果不会显示。",
                "delivery_status": "too_late",
                "soft_cutoff_triggered": True,
                "soft_cutoff_elapsed_ms": max(0, int(observed_ms) - origin_ms),
                "soft_timeout_projection_at_ms": int(observed_ms),
                "late_result_discarded": True,
                "fallback_reason": "soft_deadline_exceeded",
            }
            return True

        # Catch a response that was already late before any transaction work.
        # This also makes the hard-deadline exception below recognize the new
        # soft-timeout reason as an intentional audit projection.
        suppress_late_coach_intervention(now_ms)

        # A task-level timeout still needs a durable, user-visible audit row so
        # the UI can explain why no card appeared.  Permit only the empty
        # timeout envelope created by the orchestration layer after the
        # realtime deadline; never allow late semantic entities, revisions or
        # an intervention to bypass the normal deadline barriers below.
        late_timeout_audit = (
            isinstance(raw_coach_decision, Mapping)
            and str(raw_coach_decision.get("status") or "") == "timed_out"
            and str(raw_coach_decision.get("fallback_reason") or "")
            in {
                "provider_timeout",
                "deadline_budget_exhausted",
                "soft_deadline_exceeded",
            }
            and raw_coach_intervention is None
            and raw_follow_up is None
            and raw_topic is None
            and not raw_revisions
            and not raw_changes
        )

        response_decision_completed_at_ms: Any = None
        for candidate in (raw_coach_decision, raw_coach_intervention, response):
            if isinstance(candidate, Mapping) and candidate.get("completed_at_ms") is not None:
                response_decision_completed_at_ms = candidate.get("completed_at_ms")
                break

        def idempotent_result(event_row: sqlite3.Row) -> dict[str, Any]:
            payload = json.loads(event_row["payload_json"] or "{}")
            if str(payload.get("source") or "llm_first") != applied_event_context["source"]:
                raise IntelligenceProjectionError(
                    "intelligence response source conflicts with the applied event"
                )
            return {
                "meeting_id": meeting_id,
                "job_id": job_id,
                "idempotent": True,
                "revision_count": int(payload.get("revision_count") or 0),
                "state_change_count": int(payload.get("state_change_count") or 0),
                "follow_up": payload.get("follow_up"),
                "semantic_follow_up": payload.get("semantic_follow_up"),
                "coach_intervention": payload.get("coach_intervention"),
                "coach_decision": payload.get("coach_decision"),
                "work_item": payload.get("work_item"),
                "timing": payload.get("timing"),
                "event_context": payload.get("event_context"),
                **({"state_projection": payload["state_projection"]} if "state_projection" in payload else {}),
                **({key: payload[key] for key in ("current_attention", "accepted_topic_update", "current_need") if key in payload}),
            }

        with self._lock:
            applied_event = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                (meeting_id, response_event_key),
            ).fetchone()
            if applied_event is not None:
                return idempotent_result(applied_event)
            if document_sources and source_evidence_state(self._conn, meeting_id, document_sources) != "valid":
                raise IntelligenceEvidenceSuperseded("coach document source changed before projection")
            if input_binding:
                from .user_memory import input_context_state

                if input_context_state(self._conn, meeting_id, input_binding) != "valid":
                    raise IntelligenceEvidenceSuperseded("coach project state or memory changed before projection")
            job_row = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
                (job_id, meeting_id),
            ).fetchone()
            if job_row is None:
                raise IntelligenceProjectionError("intelligence response references an unknown job")
            request_metadata = json.loads(job_row["request_context_json"] or "{}")
            participation = request_metadata.get("profile") == "participation"
            state_only = participation and request_metadata.get("task_mode") == "discussion_state"
            if state_only and (raw_coach_intervention or raw_coach_decision or raw_follow_up or raw_revisions):
                raise IntelligenceProjectionError("discussion state may only project topic and state changes")
            if job_row["status"] == "cancelled" and job_row["error_class"] == "preempted_by_user_request":
                raise IntelligenceEvidenceSuperseded("automatic analysis was preempted by a user request")
            if participation and (
                job_row["status"] in {"cancelled", "failed"}
                or self._discussion_request_state_locked(meeting_id, request_metadata) != "valid"
            ):
                raise IntelligenceEvidenceSuperseded("participation discussion evidence is stale")
            deadline_at_ms = job_row["deadline_at_ms"]
            if deadline_at_ms is not None and now_ms >= int(deadline_at_ms) and not late_timeout_audit:
                # This barrier belongs next to the durable projection, rather
                # than the Provider timeout. A sidecar can finish after its
                # own timeout or after a new ASR final; neither may put an old
                # realtime card back into the meeting state.
                raise IntelligenceDeadlineExceeded("intelligence response arrived after its realtime deadline")
            covered_segment_ids = set(self._job_evidence_segment_ids_locked(job_row))
            own_revision_rows = self._conn.execute(
                "SELECT aggregate_id, payload_json FROM meeting_events "
                "WHERE meeting_id = ? AND type = 'transcript.segment.revised' AND causation_id = ?",
                (meeting_id, job_id),
            ).fetchall()
            own_revisions = [
                (str(row["aggregate_id"]), json.loads(row["payload_json"] or "{}"))
                for row in own_revision_rows
                if str(row["aggregate_id"]) in covered_segment_ids
            ]
            evidence_row = self._conn.execute(
                "SELECT transcript_seq, evidence_hash FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (meeting_id, job_row["evidence_segment_id"]),
            ).fetchone()
            evidence_hash_is_current = evidence_row is not None and str(evidence_row["evidence_hash"]) == str(
                job_row["evidence_hash"]
            )
            evidence_hash_was_advanced_by_job = evidence_row is not None and any(
                segment_id == str(job_row["evidence_segment_id"])
                and str(payload.get("previous_evidence_hash") or "") == str(job_row["evidence_hash"])
                and str(payload.get("evidence_hash") or "") == str(evidence_row["evidence_hash"])
                for segment_id, payload in own_revisions
            )
            if (
                evidence_row is None
                or int(evidence_row["transcript_seq"]) != int(job_row["input_transcript_seq"])
                or not (evidence_hash_is_current or evidence_hash_was_advanced_by_job)
            ):
                raise IntelligenceEvidenceSuperseded("intelligence job evidence is stale")
            paragraph_row = self._conn.execute(
                "SELECT paragraph.revision FROM semantic_paragraphs paragraph "
                "JOIN semantic_paragraph_checkpoints mapping "
                "ON mapping.meeting_id = paragraph.meeting_id "
                "AND mapping.paragraph_id = paragraph.paragraph_id "
                "WHERE mapping.meeting_id = ? AND mapping.checkpoint_id = ?",
                (meeting_id, job_row["evidence_segment_id"]),
            ).fetchone()
            expected_paragraph_revision = int(job_row["input_version"]) + len(own_revisions)
            bound_answer = (
                job_row["trigger_type"] in {"answer_ready", "user_request"}
                and bool(job_row["work_item_id"])
            )
            if paragraph_row is None or (
                not (bound_answer or participation) and int(paragraph_row["revision"]) != expected_paragraph_revision
            ):
                raise IntelligenceEvidenceSuperseded("intelligence paragraph evidence is stale")
            if is_local_reflex and isinstance(raw_coach_intervention, Mapping):
                evidence_ids = raw_coach_intervention.get("evidence_segment_ids")
                if not isinstance(evidence_ids, list) or not evidence_ids:
                    raise IntelligenceProjectionError(
                        "local_reflex intervention requires transcript evidence"
                    )
                normalized_ids = [str(item).strip() for item in evidence_ids]
                if any(not item or item not in covered_segment_ids for item in normalized_ids):
                    raise IntelligenceProjectionError(
                        "local_reflex intervention evidence is outside the job evidence"
                    )
                quote = _required(
                    str(raw_coach_intervention.get("evidence_quote") or ""),
                    "evidence_quote",
                )
                normalized_quote = _compact_evidence(quote)
                context_evidence = applied_event_context["evidence"]
                context_ids = [
                    str(item).strip()
                    for item in context_evidence.get("segment_ids") or []
                    if str(item).strip()
                ]
                if (
                    context_ids != normalized_ids
                    or _compact_evidence(context_evidence.get("quote"))
                    != normalized_quote
                ):
                    raise IntelligenceProjectionError(
                        "local_reflex event context evidence does not match the intervention"
                    )
                evidence_rows = self._conn.execute(
                    "SELECT text, normalized_text FROM transcript_segments "
                    f"WHERE meeting_id = ? AND segment_id IN ({','.join('?' for _ in normalized_ids)})",
                    (meeting_id, *normalized_ids),
                ).fetchall()
                if not any(
                    normalized_quote in _compact_evidence(str(row["normalized_text"]))
                    or normalized_quote in _compact_evidence(str(row["text"]))
                    for row in evidence_rows
                ):
                    raise IntelligenceProjectionError(
                        "local_reflex intervention evidence quote is not present"
                    )

        # Transcript revisions use their existing CAS implementation. Do this
        # before entity projection so stale evidence can never produce facts.
        revision_count = 0
        no_change_revisions: list[tuple[str, int]] = []
        for index, raw_revision in enumerate(raw_revisions):
            if not isinstance(raw_revision, Mapping):
                raise IntelligenceProjectionError(f"paragraph revision {index} is invalid")
            segment_id = _required(str(raw_revision.get("target_id") or ""), "target_id")
            if segment_id not in covered_segment_ids:
                raise IntelligenceProjectionError(f"intelligence revision is outside the job evidence: {segment_id}")
            corrected_text = _required(str(raw_revision.get("corrected_text") or ""), "corrected_text")
            expected_revision = _positive_int_or_error(
                raw_revision.get("expected_revision"),
                "expected_revision",
            )
            if not bool(raw_revision.get("changed")) and int(raw_revision.get("change_count") or 0) == 0:
                with self._lock:
                    row = self._conn.execute(
                        "SELECT revision FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                        (meeting_id, segment_id),
                    ).fetchone()
                if row is None or int(row["revision"]) != expected_revision:
                    raise IntelligenceProjectionError(f"intelligence revision is stale: {segment_id}")
                no_change_revisions.append((segment_id, expected_revision))
                continue
            with self._lock:
                row = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                    (meeting_id, segment_id),
                ).fetchone()
                revision_id = f"intelligence:{job_id}:{segment_id}:{expected_revision}"
                existing_revision = self._conn.execute(
                    "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                    (meeting_id, f"transcript.revision:{revision_id}"),
                ).fetchone()
            if existing_revision is not None:
                revision_count += 1
                continue
            if row is None:
                raise IntelligenceProjectionError(f"intelligence revision references unknown segment: {segment_id}")
            if int(row["revision"]) != expected_revision:
                raise IntelligenceProjectionError(f"intelligence revision is stale: {segment_id}")
            committed = self.commit_transcript_revision(
                meeting_id=meeting_id,
                segment_id=segment_id,
                expected_evidence_hash=str(row["evidence_hash"]),
                corrected_text=corrected_text,
                revision_id=revision_id,
                now_ms=now_ms,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
            if committed is None:
                raise IntelligenceProjectionError(f"intelligence revision lost its evidence: {segment_id}")
            revision_count += 1

        def observe_projection_clock(floor_ms: int) -> int:
            observed_ms = max(0, int(floor_ms))
            if self._projection_clock_ms is not None:
                observed_ms = max(observed_ms, int(self._projection_clock_ms()))
            return observed_ms

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            if meeting is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            already_applied = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                (meeting_id, response_event_key),
            ).fetchone()
            if already_applied is not None:
                return idempotent_result(already_applied)

            # Re-read the wall clock after this worker has acquired the write
            # transaction. An asyncio cancellation cannot stop a running
            # ``to_thread`` call, so this is the authoritative barrier against
            # a handler that finishes or waits for SQLite after its deadline.
            projection_now_ms = observe_projection_clock(now_ms)
            if is_local_reflex and isinstance(raw_coach_intervention, Mapping):
                valid_until_ms = _timing_ms(raw_coach_intervention.get("valid_until_ms"))
                if valid_until_ms is None or valid_until_ms <= projection_now_ms:
                    raise IntelligenceProjectionError(
                        "local_reflex intervention expired before projection"
                    )
            if suppress_late_coach_intervention(projection_now_ms):
                # The intervention payload has not been assembled yet, so the
                # transaction can safely emit the timeout decision instead of
                # publishing a card that crossed the product cutoff while
                # SQLite was being acquired.
                late_timeout_audit = True
            transaction_job = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
                (job_id, meeting_id),
            ).fetchone()
            transaction_deadline_at_ms = transaction_job["deadline_at_ms"] if transaction_job else None
            if transaction_job is not None and transaction_job["status"] == "cancelled" and transaction_job["error_class"] == "preempted_by_user_request":
                raise IntelligenceEvidenceSuperseded("automatic analysis was preempted during projection")
            if participation and (
                transaction_job is None or transaction_job["status"] in {"cancelled", "failed"}
                or self._discussion_request_state_locked(meeting_id, request_metadata) != "valid"
            ):
                raise IntelligenceEvidenceSuperseded("participation discussion changed during projection")
            if request_metadata.get("current_need_contract") is not None:
                # Failed/timed-out/no-attempt decisions remain auditable without
                # inventing a model assessment. Any actual card or completed
                # silence must carry the current contract, rechecked in this
                # same write transaction against the frozen source versions.
                failed_without_assessment = (raw_coach_intervention is None and response.get("current_need") is None
                    and isinstance(raw_coach_decision, Mapping)
                    and raw_coach_decision.get("status") in {"failed", "timed_out", "not_triggered", "suppressed"})
                if not failed_without_assessment:
                    frozen_ids = [item["segment_id"] for item in request_metadata["evidence"]]
                    need_sources = {item["segment_id"]: str(item["normalized_text"] or item["text"]) for item in self._conn.execute(
                        "SELECT segment_id,text,normalized_text FROM transcript_segments WHERE meeting_id=? AND segment_id IN ("
                        + ",".join("?" for _ in frozen_ids) + ")", (meeting_id, *frozen_ids)).fetchall()}
                    try:
                        current_need = validate_participation_current_need(response.get("current_need"),
                            metadata=request_metadata, paragraphs_by_id=need_sources,
                            action="intervention" if raw_coach_intervention is not None else "silent")
                    except ValueError as exc:
                        raise IntelligenceProjectionError(str(exc)) from exc
            if (
                transaction_deadline_at_ms is not None
                and projection_now_ms >= int(transaction_deadline_at_ms)
                and not late_timeout_audit
            ):
                raise IntelligenceDeadlineExceeded(
                    "intelligence response crossed its realtime deadline before projection"
                )
            now_ms = projection_now_ms

            for segment_id, expected_revision in no_change_revisions:
                result = self._conn.execute(
                    "UPDATE transcript_segments SET correction_status = 'no_change', "
                    "correction_before_text = normalized_text, correction_after_text = normalized_text, "
                    "correction_error_class = NULL, correction_updated_at_ms = ? "
                    "WHERE meeting_id = ? AND segment_id = ? AND revision = ?",
                    (now_ms, meeting_id, segment_id, expected_revision),
                )
                if result.rowcount != 1:
                    raise IntelligenceProjectionError(f"intelligence no-change target is stale: {segment_id}")

            state_change_count = 0
            current_seq = int(
                self._conn.execute(
                    "SELECT COALESCE(MAX(transcript_seq), 0) FROM transcript_segments WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()[0]
            )
            if current_seq <= 0:
                raise IntelligenceProjectionError("intelligence response requires transcript evidence")

            frozen_state_evidence = {item["segment_id"]: (item["revision"], item["evidence_hash"])
                for item in request_metadata.get("evidence") or []} if state_only else {}
            if state_only and isinstance(raw_topic, Mapping):
                for source_id in raw_topic.get("evidence_segment_ids") or []:
                    source = self._conn.execute("SELECT revision,evidence_hash FROM transcript_segments WHERE meeting_id=? AND segment_id=?",
                        (meeting_id, source_id)).fetchone()
                    if source is None or frozen_state_evidence.get(source_id) != (int(source["revision"]), source["evidence_hash"]):
                        raise IntelligenceEvidenceSuperseded("discussion topic evidence is outside frozen input")

            # Validate every declared operation before selectively rejecting an
            # unproven closure. Bad schema/quotes remain atomic failures.
            for index, raw_change in enumerate(raw_changes):
                if not isinstance(raw_change, Mapping):
                    raise IntelligenceProjectionError(f"state change {index} is invalid")
                kind = {
                    "decision": "decision_candidate",
                    "action_item": "action_item",
                    "risk": "risk",
                    "open_question": "open_question",
                }.get(str(raw_change.get("type") or "").strip())
                if kind is None:
                    raise IntelligenceProjectionError(f"state change {index} has unsupported type")
                operation = str(raw_change.get("operation") or "").strip()
                if operation not in {"add", "update", "resolve"}:
                    raise IntelligenceProjectionError(f"state change {index} has unsupported operation")
                requested_entity_id = _required(str(raw_change.get("item_id") or ""), "item_id")
                entity_id = requested_entity_id
                text = _required(str(raw_change.get("content") or ""), "content")
                evidence_ids = raw_change.get("evidence_segment_ids")
                if not isinstance(evidence_ids, list) or not evidence_ids:
                    raise IntelligenceProjectionError(f"state change {index} has no evidence IDs")
                quote = _required(str(raw_change.get("evidence_quote") or ""), "evidence_quote")
                normalized_quote = _compact_evidence(quote)
                evidence_rows = []
                for evidence_id in evidence_ids:
                    row = self._conn.execute(
                        "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                        (meeting_id, str(evidence_id)),
                    ).fetchone()
                    if row is None:
                        raise IntelligenceProjectionError(
                            f"state change {index} references unknown evidence: {evidence_id}"
                        )
                    if state_only and frozen_state_evidence.get(str(evidence_id)) != (int(row["revision"]), row["evidence_hash"]):
                        raise IntelligenceEvidenceSuperseded("discussion state operation evidence is outside frozen input")
                    evidence_rows.append(row)
                # The intelligence prompt uses canonical normalized_text. The
                # durable barrier must therefore accept a verbatim quote from
                # that exact model-visible text while still allowing a quote
                # from the preserved raw ASR text for backwards compatibility.
                if not any(
                    normalized_quote in _compact_evidence(str(row["normalized_text"]))
                    or normalized_quote in _compact_evidence(str(row["text"]))
                    for row in evidence_rows
                ):
                    raise IntelligenceProjectionError(f"state change {index} evidence quote is not present")

            if state_only:
                # One effective topic drives both formal entities and the
                # historical discussion lifecycle. An interlude must not be
                # stored as a topic switch in only one of those projections.
                raw_topic = self._attention_topic_update_locked(
                    meeting_id=meeting_id, topic_update=raw_topic,
                    attention=response.get("current_attention"), metadata=request_metadata,
                )
            if not participation or state_only:
                raw_changes, state_projection = self._filter_question_closures_locked(
                    meeting_id=meeting_id, changes=raw_changes, topic_update=raw_topic,
                    state_request_metadata=request_metadata if state_only else None)

            for raw_change in raw_changes:
                kind = {"decision": "decision_candidate", "action_item": "action_item",
                        "risk": "risk", "open_question": "open_question"}[str(raw_change["type"]).strip()]
                operation = str(raw_change["operation"]).strip()
                requested_entity_id = _required(str(raw_change["item_id"]), "item_id")
                entity_id = requested_entity_id
                text = _required(str(raw_change["content"]), "content")
                evidence_ids = raw_change["evidence_segment_ids"]
                quote = _required(str(raw_change["evidence_quote"]), "evidence_quote")
                declared_status = str(raw_change.get("status") or "").strip()
                if state_only and kind == "decision_candidate" and declared_status.lower() == "confirmed":
                    # This source-validated declaration is a known background
                    # fact. Keep raw_changes for discussion memory below, but
                    # do not create or rewrite a formal (possibly human) decision.
                    continue
                deduplicated = False
                # Question IDs name an audited question, not merely equivalent
                # prose. Content dedup must not substitute a different owner.
                if operation == "add" and not (kind == "open_question" and state_projection is not None):
                    content_key = _entity_content_key(text)
                    for candidate in self._conn.execute(
                        "SELECT * FROM meeting_entities WHERE meeting_id = ? AND kind = ? "
                        "ORDER BY first_seen_seq, entity_id",
                        (meeting_id, kind),
                    ).fetchall():
                        if _entity_content_key(candidate["text"]) == content_key:
                            entity_id = str(candidate["entity_id"])
                            deduplicated = entity_id != requested_entity_id
                            break
                existing = self._conn.execute(
                    "SELECT status FROM meeting_entities WHERE meeting_id = ? AND entity_id = ?",
                    (meeting_id, entity_id),
                ).fetchone()
                status = declared_status or (
                    "done"
                    if operation == "resolve" and kind == "action_item"
                    else "answered"
                    if operation == "resolve" and kind == "open_question"
                    else "resolved"
                    if operation == "resolve"
                    else str(existing["status"])
                    if existing is not None
                    else "candidate"
                )
                if state_only and kind == "decision_candidate" and operation in {"add", "update"} and declared_status.lower() == "adopted":
                    # Only the formal entity uses its existing confirmed label;
                    # the accepted declaration and semantic memory stay adopted.
                    status = "confirmed"
                confidence = _bounded_confidence(raw_change.get("confidence"))
                entity = {
                    "id": entity_id,
                    "text": text,
                    "status": status,
                    "confidence": confidence,
                    "evidence": {
                        "segment_id": str(evidence_ids[0]),
                        "segment_ids": [str(item) for item in evidence_ids],
                        "quote": quote,
                        "source": "llm_first",
                    },
                    "evidence_segment_ids": [str(item) for item in evidence_ids],
                    "owner": raw_change.get("owner"),
                    "deadline": raw_change.get("deadline"),
                    "updated_at_ms": now_ms,
                }
                stored = self._upsert_entity_locked(
                    meeting_id,
                    kind,
                    entity,
                    current_transcript_seq=current_seq,
                )
                event_type = {
                    "current_topic": "meeting.topic.updated",
                    "open_question": "meeting.open_question.updated",
                    "decision_candidate": "meeting.decision.updated",
                    "action_item": "meeting.action_item.updated",
                    "risk": "meeting.risk.updated",
                }[kind]
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=event_type,
                    aggregate_type="meeting_entity",
                    aggregate_id=entity_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"meeting.intelligence.{kind}:{job_id}:{entity_id}:{operation}",
                    payload={
                        "entity": stored,
                        "operation": operation,
                        "deduplicated": deduplicated,
                        "requested_item_id": requested_entity_id,
                        "evidence_quote": quote,
                        "source": "llm_first",
                    },
                    correlation_id=meeting_id,
                    causation_id=job_id,
                )
                state_change_count += 1

            previous_topic = self._meeting_state_locked(meeting_id).get("current_topic") or {}
            if isinstance(raw_topic, Mapping) and str(raw_topic.get("operation") or "").strip() != "noop":
                topic_title = _required(str(raw_topic.get("title") or ""), "topic.title")
                topic_summary = _required(str(raw_topic.get("summary") or ""), "topic.summary")
                topic = self._upsert_entity_locked(
                    meeting_id,
                    "current_topic",
                    {
                        "id": "current-topic",
                        "text": topic_title,
                        "status": "active",
                        "confidence": 1.0,
                        "evidence": {"summary": topic_summary, "source": "llm_first"},
                        "evidence_segment_ids": [],
                        "updated_at_ms": now_ms,
                    },
                    current_transcript_seq=current_seq,
                )
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="meeting.topic.updated",
                    aggregate_type="meeting_entity",
                    aggregate_id="current-topic",
                    occurred_at_ms=now_ms,
                    idempotency_key=f"meeting.intelligence.topic:{job_id}",
                    payload={"topic": topic, "summary": topic_summary, "source": "llm_first"},
                    correlation_id=meeting_id,
                    causation_id=job_id,
                )

            if not participation or state_only:
                self._observe_discussion_semantics_locked(meeting_id=meeting_id, topic_update=raw_topic,
                                                          state_changes=raw_changes, previous_topic_title=str(previous_topic.get("text") or ""),
                                                          current_seq=int(request_metadata["anchor_seq"]) if state_only else current_seq, now_ms=now_ms,
                                                          excluding_job_id=job_id if state_only else None,
                                                          state_request_metadata=request_metadata if state_only else None,
                                                          state_attention=response.get("current_attention") if state_only else None)
                self._mark_discussion_semantic_checked_locked(meeting_id, int(request_metadata["anchor_seq"]) if state_only else current_seq, now_ms)
                if state_only:
                    # Attention-only/noop responses still update in this same
                    # transaction; invalid references roll all entities back.
                    current_attention = self._apply_current_attention_locked(
                        meeting_id=meeting_id, attention=response.get("current_attention"),
                        metadata=request_metadata, now_ms=now_ms, excluding_job_id=job_id,
                    )

            # Re-sample immediately before the formal applied event. Entity
            # writes above are in this same transaction and therefore roll
            # back if the usefulness window expires while projection runs.
            event_projection_now_ms = observe_projection_clock(now_ms)
            if is_local_reflex and isinstance(raw_coach_intervention, Mapping):
                valid_until_ms = _timing_ms(raw_coach_intervention.get("valid_until_ms"))
                if valid_until_ms is None or valid_until_ms <= event_projection_now_ms:
                    raise IntelligenceProjectionError(
                        "local_reflex intervention expired before event projection"
                    )
            if (
                transaction_deadline_at_ms is not None
                and event_projection_now_ms >= int(transaction_deadline_at_ms)
                and not late_timeout_audit
            ):
                raise IntelligenceDeadlineExceeded(
                    "intelligence response crossed its realtime deadline before event projection"
                )
            now_ms = event_projection_now_ms

            # Persist the decision completion and projection clocks on the
            # same row that owns the evidence identity. The applied event and
            # every read model below are then derived from this exact row.
            self._conn.execute(
                "UPDATE jobs SET decision_completed_at_ms = ?, projected_at_ms = ?, "
                "updated_at_ms = ? WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
                (
                    _timing_ms(response_decision_completed_at_ms),
                    now_ms,
                    now_ms,
                    job_id,
                    meeting_id,
                ),
            )
            timing_job_row = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'intelligence'",
                (job_id, meeting_id),
            ).fetchone()
            if timing_job_row is None:
                raise IntelligenceProjectionError("intelligence timing job disappeared before projection")
            timing_job = self._job_dict(timing_job_row)
            timing_envelope = _intelligence_timing_envelope(timing_job)

            semantic_follow_up_payload = dict(raw_follow_up) if isinstance(raw_follow_up, Mapping) else None
            if raw_coach_intervention is not None and response.get("host_evidence"):
                self._validate_host_coach_evidence_locked(
                    meeting_id, response["host_evidence"], raw_coach_intervention,
                )
            coach_intervention_payload = (
                dict(raw_coach_intervention) if isinstance(raw_coach_intervention, Mapping) else None
            )
            coach_decision_payload = dict(raw_coach_decision) if isinstance(raw_coach_decision, Mapping) else None
            for ui_candidate in (coach_intervention_payload, coach_decision_payload):
                if ui_candidate is not None:
                    for ui_key in ("ui_render_receipt", "ui_render_measurement_version", "ui_render_input_version"):
                        ui_candidate.pop(ui_key, None)
            if participation and not state_only:
                # Coverage describes this job's actual frozen initial packet.
                # Model output and a later GET must never replace that history.
                frozen_material_context = json.loads(_json_dump(request_metadata.get("material_context") or {}))
                if coach_decision_payload is not None:
                    coach_decision_payload["material_context"] = frozen_material_context
                if coach_intervention_payload is not None:
                    coach_intervention_payload["material_context"] = json.loads(_json_dump(frozen_material_context))
            if (
                coach_decision_payload is not None
                and str(coach_decision_payload.get("status") or "") == "timed_out"
                and str(coach_decision_payload.get("status_reason") or "")
                == "soft_deadline_exceeded"
            ):
                soft_deadline = _timing_ms(coach_decision_payload.get("soft_deadline_at_ms"))
                if soft_deadline is not None:
                    frozen_at_ms = _timing_ms(coach_decision_payload.get("frozen_at_ms"))
                    origin_ms = frozen_at_ms if frozen_at_ms is not None else soft_deadline - COACH_SOFT_DELIVERY_CUTOFF_MS
                    coach_decision_payload["soft_timeout_projection_at_ms"] = now_ms
                    coach_decision_payload["soft_cutoff_elapsed_ms"] = max(
                        0,
                        now_ms - origin_ms,
                    )
                coach_decision_payload["delivery_status"] = "too_late"
                coach_decision_payload["soft_cutoff_triggered"] = True
                coach_decision_payload["late_result_discarded"] = bool(
                    coach_decision_payload.get("late_result_discarded", True)
                )
            if coach_decision_payload is not None:
                decision_id = str(coach_decision_payload.get("decision_id") or "").strip()
                if decision_id:
                    replaces_prior = coach_decision_replaces_prior_intervention(
                        {
                            "coach_decision": coach_decision_payload,
                            "coach_intervention": coach_intervention_payload,
                        },
                        coach_decision_payload,
                    )
                    lifecycle_previous_id = str(
                        coach_decision_payload.get(
                            "lifecycle_refresh_previous_decision_id"
                        )
                        or ""
                    ).strip()
                    previous_decision = (
                        self._latest_active_coach_intervention_decision_locked(
                            meeting_id,
                            excluding_decision_id=decision_id,
                        )
                        if replaces_prior and not lifecycle_previous_id
                        else None
                    )
                    previous_decision_id = (
                        lifecycle_previous_id
                        or (
                            str(previous_decision.get("decision_id") or "").strip()
                            if previous_decision is not None
                            else ""
                        )
                    )
                    coach_decision_payload["supersedes_decision_id"] = (
                        previous_decision_id or None
                        if replaces_prior
                        else None
                    )
                    coach_decision_payload.setdefault("superseded_by", None)
                    if coach_intervention_payload is not None:
                        coach_intervention_payload["supersedes_decision_id"] = (
                            previous_decision_id or None
                        )
                        coach_intervention_payload.setdefault("superseded_by", None)
            if coach_intervention_payload is not None:
                coach_intervention_payload["source_evidence"] = list(document_sources)
                coach_intervention_payload["projected_at_ms"] = now_ms
                coach_intervention_payload["dropped_at_ms"] = None
            if coach_decision_payload is not None:
                coach_decision_payload["projected_at_ms"] = now_ms
                coach_decision_payload["dropped_at_ms"] = None
                # Keep the durable evidence-to-projection chain attached to
                # the formal decision itself. Consumers that only persist or
                # transport ``coach_decision`` can still audit latency without
                # reconstructing it from the surrounding event.
                coach_decision_payload["timing"] = dict(timing_envelope)
                for key in (
                    "final_committed_at_ms",
                    "job_created_at_ms",
                    "job_started_at_ms",
                    "decision_completed_at_ms",
                    "projected_at_ms",
                ):
                    coach_decision_payload[key] = timing_envelope[key]
            agent_work_item = None
            if coach_decision_payload is not None:
                agent_work_item = self._upsert_agent_work_item_locked(
                    meeting_id=meeting_id,
                    job_id=job_id,
                    decision=coach_decision_payload,
                    intervention=coach_intervention_payload,
                    now_ms=now_ms,
                    current_seq=current_seq,
                    fallback_segment_id=str(transaction_job["evidence_segment_id"]),
                )
                coach_decision_payload["work_item_id"] = agent_work_item["work_item_id"]
                coach_decision_payload["work_item_state"] = agent_work_item["state"]
                coach_decision_payload["work_item_version"] = agent_work_item["version"]
                if coach_intervention_payload is not None:
                    coach_intervention_payload["work_item_id"] = agent_work_item["work_item_id"]
                    coach_intervention_payload["work_item_state"] = agent_work_item["state"]
                    coach_intervention_payload["work_item_version"] = agent_work_item["version"]
            follow_up_payload = (
                {
                    "question": str(
                        coach_intervention_payload.get("say_this")
                        or coach_intervention_payload.get("recommendation")
                        or ""
                    ),
                    "say_this": str(
                        coach_intervention_payload.get("say_this")
                        or coach_intervention_payload.get("recommendation")
                        or ""
                    ),
                    "reason": str(
                        coach_intervention_payload.get("why_now")
                        or coach_intervention_payload.get("reason")
                        or ""
                    ),
                    "why_now": str(
                        coach_intervention_payload.get("why_now")
                        or coach_intervention_payload.get("reason")
                        or ""
                    ),
                    "evidence_segment_ids": list(
                        coach_intervention_payload.get("evidence_segment_ids") or []
                    ),
                    "evidence_quote": str(coach_intervention_payload.get("evidence_quote") or ""),
                    "source_evidence": list(document_sources),
                    "trigger_type": coach_intervention_payload.get("trigger_type") or (coach_decision_payload or {}).get("trigger_type"),
                    "urgency": str(coach_intervention_payload.get("urgency") or "medium"),
                    "coach_event_type": str(coach_intervention_payload.get("event_type") or ""),
                    "title": str(coach_intervention_payload.get("title") or ""),
                    "confidence": coach_intervention_payload.get("confidence"),
                    **{
                        key: coach_intervention_payload[key]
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
                            "runtime_requested",
                            "runtime_used",
                            "pi_provider_attempted",
                            "fallback_error_code",
                            "fallback_reason",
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
                            "lifecycle_action",
                            "supersedes_decision_id",
                            "superseded_by",
                            "coach_profile", "analysis_kind", "proposal_type", "topic_id", "analysis_basis_revision",
                             "supporting_facts", "assumptions",
                             "material_context",
                        )
                        if coach_intervention_payload.get(key) is not None
                    },
                }
                if coach_intervention_payload is not None
                else None
            )
            if coach_intervention_payload is None and coach_decision_payload is None:
                # Preserve the pre-provenance event contract for callers that
                # still submit only the semantic follow-up. New production
                # responses always include an explicit coach decision, so the
                # two lanes remain distinguishable there.
                follow_up_payload = semantic_follow_up_payload
            if document_sources and source_evidence_state(self._conn, meeting_id, document_sources) != "valid":
                raise IntelligenceEvidenceSuperseded("coach document source changed during projection")
            if input_binding and input_context_state(self._conn, meeting_id, input_binding) != "valid":
                raise IntelligenceEvidenceSuperseded("coach project state or memory changed during projection")
            if (document_sources or input_binding) and coach_decision_payload is not None and coach_intervention_payload is not None:
                coach_decision_payload["source_evidence"] = list(document_sources)
                self._conn.execute(
                    "INSERT INTO coach_source_bindings(meeting_id,decision_id,job_id,source_evidence_json,input_context_json,payload_json,created_at_ms) VALUES(?,?,?,?,?,?,?)",
                    (meeting_id, coach_decision_payload["decision_id"], job_id, json.dumps(document_sources, ensure_ascii=False), json.dumps(input_binding, ensure_ascii=False), json.dumps(coach_decision_payload, ensure_ascii=False), now_ms),
                )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.intelligence.applied",
                aggregate_type="meeting_intelligence",
                aggregate_id=job_id,
                occurred_at_ms=now_ms,
                idempotency_key=response_event_key,
                payload={
                    "job_id": job_id,
                    "revision_count": revision_count,
                    "state_change_count": state_change_count,
                    **({"state_projection": state_projection} if state_projection is not None else {}),
                    **({"current_attention": current_attention, "accepted_topic_update": raw_topic}
                       if current_attention is not None else {}),
                    **({"current_need": current_need} if current_need is not None else {}),
                    "follow_up": follow_up_payload,
                    "semantic_follow_up": semantic_follow_up_payload,
                    "coach_intervention": coach_intervention_payload,
                    "coach_decision": coach_decision_payload,
                    "work_item": agent_work_item,
                    "timing": timing_envelope,
                    "final_committed_at_ms": timing_envelope["final_committed_at_ms"],
                    "job_created_at_ms": timing_envelope["job_created_at_ms"],
                    "job_started_at_ms": timing_envelope["job_started_at_ms"],
                    "decision_completed_at_ms": timing_envelope["decision_completed_at_ms"],
                    "projected_at_ms": timing_envelope["projected_at_ms"],
                    **applied_event_context,
                    **publication_marker(request_metadata, coach_decision_payload, coach_intervention_payload,
                                         input_version=int(transaction_job["input_version"])),
                    **(
                        {"event_context": dict(applied_event_context)}
                        if is_local_reflex
                        else {}
                    ),
                },
                correlation_id=meeting_id,
                causation_id=job_id,
            )
        return {
            "meeting_id": meeting_id,
            "job_id": job_id,
            "idempotent": False,
            "revision_count": revision_count,
            "state_change_count": state_change_count,
            **({"state_projection": state_projection} if state_projection is not None else {}),
            **({"current_attention": current_attention, "accepted_topic_update": raw_topic}
               if current_attention is not None else {}),
            **({"current_need": current_need} if current_need is not None else {}),
            "follow_up": follow_up_payload,
            "semantic_follow_up": semantic_follow_up_payload,
            "coach_intervention": coach_intervention_payload,
            "coach_decision": coach_decision_payload,
            "work_item": agent_work_item,
            "timing": timing_envelope,
            "event_context": (
                dict(applied_event_context) if is_local_reflex else None
            ),
        }

    def upsert_suggestion_draft(
        self,
        *,
        suggestion_id: str,
        meeting_id: str,
        job_id: str | None,
        generation_id: str,
        evidence_segment_id: str,
        evidence_transcript_seq: int,
        evidence_hash: str,
        state_revision: int,
        draft_text: str,
        draft_seq: int,
        now_ms: int,
        kind: str = "follow_up",
        question_text: str | None = None,
        runtime: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        lease_owner: str | None = None,
    ) -> dict[str, Any]:
        suggestion_id = _required(suggestion_id, "suggestion_id")
        meeting_id = _required(meeting_id, "meeting_id")
        generation_id = _required(generation_id, "generation_id")
        evidence_segment_id = _required(evidence_segment_id, "evidence_segment_id")
        evidence_hash = _required(evidence_hash, "evidence_hash")
        evidence_transcript_seq = int(evidence_transcript_seq)
        state_revision = int(state_revision)
        draft_seq = int(draft_seq)
        now_ms = max(0, int(now_ms))
        normalized_kind = str(kind or "follow_up").strip().lower()
        if normalized_kind not in {"follow_up", "answer"}:
            raise ValueError("suggestion kind must be follow_up or answer")
        normalized_question = " ".join(str(question_text or "").split()) or None
        if normalized_kind == "answer" and normalized_question is None:
            raise ValueError("answer suggestion requires question_text")
        normalized_runtime = " ".join(str(runtime or "").split()) or None
        normalized_provider = " ".join(str(provider or "").split()) or None
        normalized_model = " ".join(str(model or "").split()) or None
        if evidence_transcript_seq <= 0 or state_revision <= 0 or draft_seq < 0:
            raise ValueError("suggestion versions must be positive and draft_seq non-negative")
        normalized_lease_owner = str(lease_owner or "").strip() or None
        if normalized_lease_owner is not None and not str(job_id or "").strip():
            raise ValueError("lease_owner requires job_id")

        with self._write_transaction():
            if normalized_lease_owner is not None:
                self._assert_job_lease_locked(
                    job_id=str(job_id),
                    lease_owner=normalized_lease_owner,
                    now_ms=now_ms,
                )
            evidence_row = self._conn.execute(
                "SELECT transcript_seq, evidence_hash FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (meeting_id, evidence_segment_id),
            ).fetchone()
            if (
                evidence_row is None
                or int(evidence_row["transcript_seq"]) != evidence_transcript_seq
                or str(evidence_row["evidence_hash"]) != evidence_hash
            ):
                raise StaleEvidenceError("suggestion draft references a superseded transcript revision")
            existing = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,)
            ).fetchone()
            changed = False
            event_type = "suggestion.draft.started"
            if existing is None:
                self._conn.execute(
                    "INSERT INTO suggestions ("
                    "suggestion_id, meeting_id, job_id, generation_id, kind, question_text, "
                    "runtime, provider, model, evidence_segment_id, "
                    "evidence_transcript_seq, evidence_hash, state_revision, status, "
                    "draft_text, draft_seq, created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?)",
                    (
                        suggestion_id,
                        meeting_id,
                        job_id,
                        generation_id,
                        normalized_kind,
                        normalized_question,
                        normalized_runtime,
                        normalized_provider,
                        normalized_model,
                        evidence_segment_id,
                        evidence_transcript_seq,
                        evidence_hash,
                        state_revision,
                        str(draft_text),
                        draft_seq,
                        now_ms,
                        now_ms,
                    ),
                )
                changed = True
            else:
                immutable = {
                    "meeting_id": meeting_id,
                    "job_id": job_id,
                    "generation_id": generation_id,
                    "kind": normalized_kind,
                    "question_text": normalized_question,
                    "evidence_segment_id": evidence_segment_id,
                    "evidence_transcript_seq": evidence_transcript_seq,
                    "evidence_hash": evidence_hash,
                    "state_revision": state_revision,
                }
                conflicts = {key: (existing[key], value) for key, value in immutable.items() if existing[key] != value}
                if conflicts:
                    raise ValueError(f"suggestion_id {suggestion_id!r} has conflicting identity: {conflicts}")
                if existing["status"] == "draft" and draft_seq > int(existing["draft_seq"]):
                    result = self._conn.execute(
                        "UPDATE suggestions SET draft_text = ?, draft_seq = ?, "
                        "runtime = COALESCE(?, runtime), provider = COALESCE(?, provider), "
                        "model = COALESCE(?, model), updated_at_ms = ? "
                        "WHERE suggestion_id = ? AND status = 'draft' AND draft_seq < ?",
                        (
                            str(draft_text),
                            draft_seq,
                            normalized_runtime,
                            normalized_provider,
                            normalized_model,
                            now_ms,
                            suggestion_id,
                            draft_seq,
                        ),
                    )
                    changed = result.rowcount == 1
                    event_type = "suggestion.draft.delta"
            row = self._conn.execute("SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,)).fetchone()
            suggestion = self._suggestion_dict(row)
            if changed:
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=event_type,
                    aggregate_type="suggestion",
                    aggregate_id=suggestion_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"suggestion.draft:{suggestion_id}:{draft_seq}",
                    payload=suggestion,
                    correlation_id=generation_id,
                    causation_id=job_id,
                )
        return suggestion

    def get_suggestion(self, suggestion_id: str) -> dict[str, Any] | None:
        suggestion_id = _required(suggestion_id, "suggestion_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
        return self._suggestion_dict(row) if row is not None else None

    def update_suggestion_error(
        self,
        *,
        suggestion_id: str,
        error_class: str | None,
        now_ms: int,
        expected_job_id: str,
        expected_lease_owner: str,
    ) -> dict[str, Any]:
        """Expose transient Answer availability without terminating its draft."""

        suggestion_id = _required(suggestion_id, "suggestion_id")
        expected_job_id = _required(expected_job_id, "expected_job_id")
        expected_lease_owner = _required(expected_lease_owner, "expected_lease_owner")
        normalized_error = " ".join(str(error_class or "").split()) or None
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._assert_job_lease_locked(
                job_id=expected_job_id,
                lease_owner=expected_lease_owner,
                now_ms=now_ms,
            )
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ? AND job_id = ?",
                (suggestion_id, expected_job_id),
            ).fetchone()
            if row is None or str(row["status"]) != "draft":
                raise KeyError(f"active suggestion draft not found: {suggestion_id}")
            if row["error_class"] == normalized_error:
                return self._suggestion_dict(row)
            draft_seq = int(row["draft_seq"]) + 1
            self._conn.execute(
                "UPDATE suggestions SET error_class = ?, draft_seq = ?, updated_at_ms = ? "
                "WHERE suggestion_id = ? AND job_id = ? AND status = 'draft'",
                (
                    normalized_error,
                    draft_seq,
                    now_ms,
                    suggestion_id,
                    expected_job_id,
                ),
            )
            updated_row = self._conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
            updated = self._suggestion_dict(updated_row)
            self._append_event_locked(
                meeting_id=str(updated_row["meeting_id"]),
                event_type="suggestion.draft.delta",
                aggregate_type="suggestion",
                aggregate_id=suggestion_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"suggestion.availability:{suggestion_id}:{draft_seq}",
                payload=updated,
                correlation_id=str(updated_row["generation_id"]),
                causation_id=expected_job_id,
            )
        return updated

    def end_meeting(
        self,
        *,
        meeting_id: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            # A realtime intelligence request is useful only while the live
            # meeting is open. Cancel work that has not entered the provider
            # yet in this transaction so correction can proceed immediately
            # after end. A running request is deliberately left alone: the
            # handler owns its provider reservation and releases it in its
            # ``finally`` block when the synchronous request returns.
            self._cancel_pending_intelligence_locked(
                meeting_id=meeting_id,
                now_ms=now_ms,
            )
            if row["state"] != "ended":
                self._conn.execute(
                    "UPDATE meetings SET state = 'ended', ended_at_ms = ?, "
                    "revision = revision + 1, updated_at_ms = ? WHERE id = ?",
                    (now_ms, now_ms, meeting_id),
                )
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="meeting.ended",
                    aggregate_type="meeting",
                    aggregate_id=meeting_id,
                    occurred_at_ms=now_ms,
                    idempotency_key="meeting.ended",
                    payload={"meeting_id": meeting_id, "state": "ended", "ended_at_ms": now_ms},
                    correlation_id=correlation_id,
                )
                active_paragraphs = self._conn.execute(
                    "SELECT paragraph_id FROM semantic_paragraphs WHERE meeting_id = ? AND status = 'active'",
                    (meeting_id,),
                ).fetchall()
                if active_paragraphs:
                    self._conn.execute(
                        "UPDATE semantic_paragraphs SET status = 'stable', updated_at_ms = ? "
                        "WHERE meeting_id = ? AND status = 'active'",
                        (now_ms, meeting_id),
                    )
                latest_segment = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                    "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT 1",
                    (meeting_id,),
                ).fetchone()
                if latest_segment is not None:
                    review_source = self._canonical_transcript_state_locked(meeting_id)
                    existing_correction = self._conn.execute(
                        "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
                        "AND input_transcript_seq = ? AND input_version = ? "
                        "AND evidence_segment_id = ? AND evidence_hash = ? "
                        "AND status IN ('pending', 'running', 'retry_wait', 'succeeded') LIMIT 1",
                        (
                            meeting_id,
                            int(latest_segment["transcript_seq"]),
                            int(latest_segment["revision"]),
                            str(latest_segment["segment_id"]),
                            str(latest_segment["evidence_hash"]),
                        ),
                    ).fetchone()
                    end_job_specs = [
                        ("minutes", 60),
                        ("approach", 50),
                        ("index", 40),
                    ]
                    end_job_specs.insert(0, ("correction", 120))
                    for kind, priority in end_job_specs:
                        if kind == "correction" and existing_correction is not None:
                            continue
                        job_id = _stable_id("job", meeting_id, "meeting.ended", kind)
                        deadline_at_ms = (
                            now_ms + REVIEW_JOB_DEADLINE_MS
                            if kind in REVIEW_JOB_KINDS
                            else None
                        )
                        self._conn.execute(
                            "INSERT OR IGNORE INTO jobs ("
                            "id, meeting_id, kind, status, priority, input_transcript_seq, "
                            "input_version, evidence_segment_id, evidence_hash, generation_id, "
                            "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
                            "deadline_at_ms, created_at_ms, updated_at_ms"
                            ") VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, NULL, ?, 0, 3, ?, ?, ?, ?)",
                            (
                                job_id,
                                meeting_id,
                                kind,
                                priority,
                                int(latest_segment["transcript_seq"]),
                                review_source["revision"] if kind in REVIEW_JOB_KINDS else int(latest_segment["revision"]),
                                str(latest_segment["segment_id"]),
                                review_source["hash"] if kind in REVIEW_JOB_KINDS else str(latest_segment["evidence_hash"]),
                                f"{kind}:{meeting_id}:meeting.ended",
                                now_ms,
                                deadline_at_ms,
                                now_ms,
                                now_ms,
                            ),
                        )
            ended = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
        return self._meeting_dict(ended)

    def _cancel_pending_intelligence_locked(
        self,
        *,
        meeting_id: str,
        now_ms: int,
    ) -> list[str]:
        """Cancel unclaimed realtime intelligence for a meeting.

        This helper must run under ``_write_transaction``. Running jobs are
        intentionally excluded because their in-process Provider request
        cannot be forcefully interrupted without risking overlapping work
        once the correction lane is released.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        rows = self._conn.execute(
            "SELECT id FROM jobs WHERE meeting_id = ? AND kind = 'intelligence' "
            "AND status IN ('pending', 'retry_wait') ORDER BY created_at_ms, id",
            (meeting_id,),
        ).fetchall()
        if not rows:
            return []
        job_ids = [str(row["id"]) for row in rows]
        self._conn.execute(
            "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
            "lease_until_ms = NULL, error_class = 'meeting_ended', "
            "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
            "WHERE meeting_id = ? AND kind = 'intelligence' "
            "AND status IN ('pending', 'retry_wait')",
            (now_ms, now_ms, meeting_id),
        )
        return job_ids

    def save_suggestion_feedback(
        self,
        *,
        meeting_id: str,
        suggestion_id: str,
        feedback: str,
        now_ms: int,
        correlation_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        suggestion_id = _required(suggestion_id, "suggestion_id")
        feedback = _required(feedback, "feedback")
        if feedback not in {"kept", "ignored", "false_positive", "too_late"}:
            raise ValueError(f"unsupported suggestion feedback: {feedback}")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ?",
                (meeting_id, suggestion_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"suggestion not found: {suggestion_id}")
            if row["feedback"] != feedback:
                self._conn.execute(
                    "UPDATE suggestions SET feedback = ?, feedback_at_ms = ?, updated_at_ms = ? "
                    "WHERE meeting_id = ? AND suggestion_id = ?",
                    (feedback, now_ms, now_ms, meeting_id, suggestion_id),
                )
                updated_row = self._conn.execute(
                    "SELECT * FROM suggestions WHERE meeting_id = ? AND suggestion_id = ?",
                    (meeting_id, suggestion_id),
                ).fetchone()
                updated = self._suggestion_dict(updated_row)
                feedback_seq = int(self._conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM meeting_events WHERE meeting_id=?", (meeting_id,)).fetchone()[0])
                feedback_context = {
                    "question": row["question_text"] if "question_text" in row.keys() else None,
                    "generation_id": row["generation_id"],
                    "evidence_hash": row["evidence_hash"],
                    "input_context": json.loads(row["input_context_json"] or "{}"),
                    "source_evidence": json.loads(row["source_evidence_json"] or "[]"),
                }
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="suggestion.feedback.updated",
                    aggregate_type="suggestion",
                    aggregate_id=suggestion_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"suggestion.feedback:{suggestion_id}:{feedback}:{feedback_seq}",
                    payload={**updated, "feedback_context": feedback_context},
                    correlation_id=correlation_id,
                )
            else:
                updated = self._suggestion_dict(row)
        return updated

    def create_import_job(
        self,
        *,
        meeting_id: str,
        source_relative_path: str,
        original_filename: str,
        file_size_bytes: int,
        now_ms: int,
        max_attempts: int = 3,
        defer_transcription: bool = False,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        source_relative_path = _required(source_relative_path, "source_relative_path")
        original_filename = _required(original_filename, "original_filename")
        file_size_bytes = int(file_size_bytes)
        max_attempts = int(max_attempts)
        now_ms = max(0, int(now_ms))
        if file_size_bytes <= 0:
            raise ValueError("file_size_bytes must be positive")
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        job_id = _stable_id("recording_import", meeting_id)

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if (
                self._conn.execute(
                    "SELECT 1 FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                is None
            ):
                raise KeyError(f"meeting not found: {meeting_id}")
            existing = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            if existing is not None:
                conflicts = [
                    field
                    for field, expected in (
                        ("source_relative_path", source_relative_path),
                        ("original_filename", original_filename),
                        ("file_size_bytes", file_size_bytes),
                        ("max_attempts", max_attempts),
                    )
                    if existing[field] != expected
                ]
                if conflicts:
                    raise ValueError(
                        "recording import job was retried with conflicting fields: " + ", ".join(conflicts)
                    )
                return self._import_job_dict(existing)
            self._conn.execute(
                "INSERT INTO recording_import_jobs ("
                "id, meeting_id, status, stage, progress, source_relative_path, "
                "original_filename, file_size_bytes, attempts, max_attempts, "
                "next_attempt_at_ms, created_at_ms, updated_at_ms, error_class"
                ") VALUES (?, ?, 'pending', 'reading', 0, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    source_relative_path,
                    original_filename,
                    file_size_bytes,
                    max_attempts,
                    now_ms,
                    now_ms,
                    now_ms,
                    "user_deferred" if defer_transcription else None,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def get_import_job(self, job_id: str) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"recording import job not found: {job_id}")
        return self._import_job_dict(row)

    def list_import_jobs(
        self,
        *,
        meeting_id: str | None = None,
        statuses: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            parameters.append(_required(meeting_id, "meeting_id"))
        if statuses:
            normalized_statuses = tuple(_required(status, "status") for status in statuses)
            invalid = sorted(set(normalized_statuses) - set(JOB_STATUSES))
            if invalid:
                raise ValueError(f"unsupported import job statuses: {invalid}")
            clauses.append(f"status IN ({','.join('?' for _ in normalized_statuses)})")
            parameters.extend(normalized_statuses)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_import_jobs" + where + " ORDER BY created_at_ms, id",
                parameters,
            ).fetchall()
        return [self._import_job_dict(row) for row in rows]

    def claim_import_job(
        self,
        *,
        worker_id: str,
        now_ms: int,
        lease_ms: int,
    ) -> dict[str, Any] | None:
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._write_transaction():
            self._recover_interrupted_import_jobs_locked(now_ms)
            candidate = self._conn.execute(
                "SELECT id FROM recording_import_jobs "
                "WHERE status IN ('pending', 'retry_wait') AND next_attempt_at_ms <= ? "
                "AND error_class IS NOT 'user_deferred' "
                "AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_import_jobs.meeting_id) "
                "ORDER BY next_attempt_at_ms, created_at_ms, id LIMIT 1",
                (now_ms,),
            ).fetchone()
            if candidate is None:
                return None
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = 'running', attempts = attempts + 1, "
                "lease_owner = ?, lease_until_ms = ?, error_class = NULL, error_message = NULL, "
                "completed_at_ms = NULL, updated_at_ms = ? WHERE id = ? "
                "AND status IN ('pending', 'retry_wait') AND next_attempt_at_ms <= ? "
                "AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_import_jobs.meeting_id)",
                (worker_id, now_ms + lease_ms, now_ms, candidate["id"], now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (candidate["id"],),
            ).fetchone()
        return self._import_job_dict(row)

    def update_import_job_stage(
        self,
        *,
        job_id: str,
        worker_id: str,
        stage: str,
        progress: int,
        now_ms: int,
        lease_ms: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        stage = _validated_import_stage(stage)
        progress = int(progress)
        now_ms = max(0, int(now_ms))
        if stage == "completed":
            raise ValueError("use complete_import_job to mark the completed stage")
        if not 0 <= progress < 100:
            raise ValueError("progress must be between 0 and 99 while an import job is running")
        if lease_ms is not None and int(lease_ms) <= 0:
            raise ValueError("lease_ms must be positive when provided")

        with self._write_transaction():
            current = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if (
                current is None
                or current["status"] != "running"
                or current["lease_owner"] != worker_id
                or int(current["lease_until_ms"] or 0) <= now_ms
            ):
                return None
            if IMPORT_JOB_STAGES.index(stage) < IMPORT_JOB_STAGES.index(str(current["stage"])):
                raise ValueError("import job stage cannot move backwards")
            if progress < int(current["progress"]):
                raise ValueError("import job progress cannot move backwards")
            renewed_until_ms = now_ms + int(lease_ms) if lease_ms is not None else None
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET stage = ?, progress = ?, "
                "lease_until_ms = CASE WHEN ? IS NULL THEN lease_until_ms ELSE ? END, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (
                    stage,
                    progress,
                    renewed_until_ms,
                    renewed_until_ms,
                    now_ms,
                    job_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def complete_import_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            current = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if current is not None and current["status"] == "succeeded":
                return self._import_job_dict(current)
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = 'succeeded', stage = 'completed', "
                "progress = 100, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = NULL, error_message = NULL, completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (now_ms, now_ms, job_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def fail_import_job(
        self,
        *,
        job_id: str,
        worker_id: str,
        error_class: str,
        now_ms: int,
        error_message: str | None = None,
        retryable: bool = False,
        next_attempt_at_ms: int | None = None,
    ) -> dict[str, Any] | None:
        job_id = _required(job_id, "job_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        normalized_error_message = str(error_message or "").strip() or None
        now_ms = max(0, int(now_ms))
        retry_at_ms = max(now_ms, int(next_attempt_at_ms or now_ms))
        with self._write_transaction():
            current = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if current is None:
                return None
            if current["status"] in {"retry_wait", "failed"}:
                if current["error_class"] == error_class and current["error_message"] == normalized_error_message:
                    return self._import_job_dict(current)
                return None
            terminal = not retryable or int(current["attempts"]) >= int(current["max_attempts"])
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = ?, next_attempt_at_ms = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = ?, error_message = ?, "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (
                    "failed" if terminal else "retry_wait",
                    retry_at_ms,
                    error_class,
                    normalized_error_message,
                    now_ms if terminal else None,
                    now_ms,
                    job_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def retry_import_job(
        self,
        *,
        job_id: str,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Start a fresh user-requested attempt without re-uploading the source."""

        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            current = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if current is None:
                return None
            if current["status"] != "failed" and not (current["status"] == "pending" and current["error_class"] == "user_deferred"):
                raise ValueError("only failed recording import jobs can be retried")
            if (
                self._conn.execute(
                    "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                    (current["meeting_id"],),
                ).fetchone()
                is not None
            ):
                return None
            result = self._conn.execute(
                "UPDATE recording_import_jobs SET status = 'pending', stage = 'reading', "
                "progress = 0, attempts = 0, next_attempt_at_ms = ?, lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = NULL, error_message = NULL, "
                "completed_at_ms = NULL, updated_at_ms = ? WHERE id = ? AND status = ?",
                (now_ms, now_ms, job_id, current["status"]),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._import_job_dict(row)

    def recover_interrupted_import_jobs(self, *, now_ms: int) -> int:
        with self._write_transaction():
            return self._recover_interrupted_import_jobs_locked(max(0, int(now_ms)))

    def _recover_interrupted_import_jobs_locked(self, now_ms: int) -> int:
        rows = self._conn.execute(
            "SELECT j.*, EXISTS(SELECT 1 FROM meeting_tombstones t "
            "WHERE t.meeting_id = j.meeting_id) AS tombstoned "
            "FROM recording_import_jobs j WHERE j.status = 'running' "
            "AND j.lease_until_ms IS NOT NULL AND j.lease_until_ms <= ?",
            (now_ms,),
        ).fetchall()
        for row in rows:
            cancelled = bool(row["tombstoned"])
            terminal = cancelled or int(row["attempts"]) >= int(row["max_attempts"])
            self._conn.execute(
                "UPDATE recording_import_jobs SET status = ?, next_attempt_at_ms = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = ?, error_message = ?, "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running' "
                "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?",
                (
                    "cancelled" if cancelled else "failed" if terminal else "retry_wait",
                    now_ms,
                    "meeting_deleted" if cancelled else "lease_expired",
                    (
                        "meeting deletion cancelled the interrupted import"
                        if cancelled
                        else "the import worker lease expired before completion"
                    ),
                    now_ms if terminal else None,
                    now_ms,
                    row["id"],
                    now_ms,
                ),
            )
        return len(rows)

    def begin_recording(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        source_type: str,
        sample_rate_hz: int,
        lease_owner: str,
        lease_ms: int,
        now_ms: int,
        output_relative_path: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        source_type = _required(source_type, "source_type")
        lease_owner = _required(lease_owner, "lease_owner")
        epoch = int(epoch)
        sample_rate_hz = int(sample_rate_hz)
        lease_ms = int(lease_ms)
        now_ms = max(0, int(now_ms))
        if epoch < 0:
            raise ValueError("recording epoch must be non-negative")
        if sample_rate_hz <= 0 or lease_ms <= 0:
            raise ValueError("sample_rate_hz and lease_ms must be positive")
        if output_relative_path is not None:
            output_relative_path = resolve_realtime_recording_layout(
                recording={"meeting_id": meeting_id, "track": track, "epoch": epoch,
                           "output_relative_path": output_relative_path}, chunks=[],
            )["output_relative_path"]

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            self._conn.execute(
                "INSERT INTO meetings ("
                "id, state, started_at_ms, latest_seq, revision, created_at_ms, updated_at_ms"
                ") VALUES (?, 'live', ?, 0, 1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "state = CASE WHEN meetings.state = 'ended' THEN 'ended' ELSE 'live' END, "
                "updated_at_ms = excluded.updated_at_ms",
                (meeting_id, now_ms, now_ms, now_ms),
            )
            existing = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            if existing is not None and existing["status"] == "exporting":
                raise RuntimeError("recording cannot resume while its export is running")
            if (
                existing is not None
                and existing["status"] == "active"
                and int(existing["lease_until_ms"] or 0) > now_ms
                and existing["lease_owner"] != lease_owner
            ):
                raise RuntimeError("recording lease is already owned by another capture")
            same_active_capture = bool(
                existing is not None
                and existing["status"] == "active"
                and existing["lease_owner"] == lease_owner
                and int(existing["lease_until_ms"] or 0) > now_ms
            )
            capture_generation = (
                1 if existing is None else int(existing["capture_generation"]) + (0 if same_active_capture else 1)
            )
            aggregate = self._recording_aggregate_locked(meeting_id, track, epoch)
            self._conn.execute(
                "INSERT INTO recording_sessions ("
                "meeting_id, track, epoch, source_type, capture_generation, status, "
                "sample_rate_hz, chunk_count, "
                "sample_count, duration_ms, file_size_bytes, lease_owner, lease_until_ms, "
                "journal_sha256, "
                "output_relative_path, started_at_ms, updated_at_ms"
                ") VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(meeting_id, track, epoch) DO UPDATE SET "
                "source_type = excluded.source_type, status = 'active', "
                "capture_generation = excluded.capture_generation, "
                "sample_rate_hz = excluded.sample_rate_hz, chunk_count = excluded.chunk_count, "
                "sample_count = excluded.sample_count, duration_ms = excluded.duration_ms, "
                "file_size_bytes = excluded.file_size_bytes, lease_owner = excluded.lease_owner, "
                "lease_until_ms = excluded.lease_until_ms, error_class = NULL, "
                "journal_sha256 = excluded.journal_sha256, "
                "output_relative_path = excluded.output_relative_path, "
                "completed_at_ms = NULL, updated_at_ms = excluded.updated_at_ms",
                (
                    meeting_id,
                    track,
                    epoch,
                    source_type,
                    capture_generation,
                    sample_rate_hz,
                    aggregate["chunk_count"],
                    aggregate["sample_count"],
                    aggregate["duration_ms"],
                    aggregate["file_size_bytes"],
                    lease_owner,
                    now_ms + lease_ms,
                    aggregate["journal_sha256"],
                    output_relative_path or f"audio_assets/{meeting_id}/audio.wav",
                    now_ms if existing is None else int(existing["started_at_ms"]),
                    now_ms,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            recording = self._recording_session_dict(row)
            if existing is None or not same_active_capture:
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="recording.started",
                    aggregate_type="recording_session",
                    aggregate_id=f"{track}:{epoch}",
                    occurred_at_ms=now_ms,
                    idempotency_key=(f"recording.started:{track}:{epoch}:generation:{capture_generation}"),
                    payload=recording,
                    correlation_id=meeting_id,
                )
        return recording

    def register_imported_recording(
        self,
        *,
        meeting_id: str,
        source_type: str,
        relative_path: str,
        sha256: str,
        sample_rate_hz: int,
        sample_count: int,
        duration_ms: int,
        file_size_bytes: int,
        started_at_ms: int,
        now_ms: int,
    ) -> dict[str, Any]:
        """Register an already assembled file as a durable V2 recording."""

        meeting_id = _required(meeting_id, "meeting_id")
        source_type = _required(source_type, "source_type")
        relative_path = _required(relative_path, "relative_path")
        sha256 = _required(sha256, "sha256")
        sample_rate_hz = int(sample_rate_hz)
        sample_count = int(sample_count)
        duration_ms = int(duration_ms)
        file_size_bytes = int(file_size_bytes)
        started_at_ms = max(0, int(started_at_ms))
        now_ms = max(0, int(now_ms))
        if min(sample_rate_hz, sample_count, duration_ms, file_size_bytes) <= 0:
            raise ValueError("imported recording dimensions must be positive")

        chunk = {
            "chunk_seq": 0,
            "name": Path(relative_path).name,
            "sample_count": sample_count,
            "file_size_bytes": file_size_bytes,
            "sha256": sha256,
        }
        journal_sha256 = audio_chunk_journal_sha256([chunk])
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            if meeting is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            existing_chunk = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = 'microphone' "
                "AND epoch = 0 AND chunk_seq = 0",
                (meeting_id,),
            ).fetchone()
            if existing_chunk is None:
                self._conn.execute(
                    "INSERT INTO audio_chunks ("
                    "meeting_id, track, epoch, chunk_seq, relative_path, sha256, "
                    "sample_rate_hz, sample_count, duration_ms, file_size_bytes, status, created_at_ms"
                    ") VALUES (?, 'microphone', 0, 0, ?, ?, ?, ?, ?, ?, 'committed', ?)",
                    (
                        meeting_id,
                        relative_path,
                        sha256,
                        sample_rate_hz,
                        sample_count,
                        duration_ms,
                        file_size_bytes,
                        now_ms,
                    ),
                )
            else:
                expected = {
                    "relative_path": relative_path,
                    "sha256": sha256,
                    "sample_rate_hz": sample_rate_hz,
                    "sample_count": sample_count,
                    "duration_ms": duration_ms,
                    "file_size_bytes": file_size_bytes,
                    "status": "committed",
                }
                conflicts = {
                    key: (existing_chunk[key], value) for key, value in expected.items() if existing_chunk[key] != value
                }
                if conflicts:
                    raise ValueError(f"imported recording was retried with conflicting content: {conflicts}")

            existing_recording = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = 'microphone' AND epoch = 0",
                (meeting_id,),
            ).fetchone()
            if existing_recording is None:
                self._conn.execute(
                    "INSERT INTO recording_sessions ("
                    "meeting_id, track, epoch, source_type, capture_generation, status, sample_rate_hz, "
                    "chunk_count, sample_count, duration_ms, file_size_bytes, lease_owner, lease_until_ms, "
                    "journal_sha256, output_relative_path, output_sha256, output_file_size_bytes, "
                    "started_at_ms, sealed_at_ms, completed_at_ms, updated_at_ms"
                    ") VALUES (?, 'microphone', 0, ?, 1, 'ready', ?, 1, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        meeting_id,
                        source_type,
                        sample_rate_hz,
                        sample_count,
                        duration_ms,
                        file_size_bytes,
                        journal_sha256,
                        relative_path,
                        sha256,
                        file_size_bytes,
                        started_at_ms,
                        now_ms,
                        now_ms,
                        now_ms,
                    ),
                )
            else:
                if existing_recording["status"] != "ready" or existing_recording["output_sha256"] != sha256:
                    raise ValueError("imported recording was retried with conflicting recording state")

            event_key = f"recording.imported:{sha256}"
            if (
                self._conn.execute(
                    "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                    (meeting_id, event_key),
                ).fetchone()
                is None
            ):
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="recording.imported",
                    aggregate_type="recording_session",
                    aggregate_id="microphone:0",
                    occurred_at_ms=now_ms,
                    idempotency_key=event_key,
                    payload={
                        "meeting_id": meeting_id,
                        "track": "microphone",
                        "epoch": 0,
                        "source_type": source_type,
                        "status": "ready",
                        "relative_path": relative_path,
                        "sha256": sha256,
                        "duration_ms": duration_ms,
                    },
                    correlation_id=meeting_id,
                )
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = 'microphone' AND epoch = 0",
                (meeting_id,),
            ).fetchone()
        return self._recording_session_dict(row)

    def heartbeat_recording(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        lease_owner: str,
        lease_ms: int,
        now_ms: int,
    ) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        lease_owner = _required(lease_owner, "lease_owner")
        epoch = int(epoch)
        lease_ms = int(lease_ms)
        now_ms = max(0, int(now_ms))
        if epoch < 0 or lease_ms <= 0:
            raise ValueError("recording epoch must be non-negative and lease_ms positive")
        with self._write_transaction():
            if (
                self._conn.execute(
                    "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()
                is not None
            ):
                return False
            result = self._conn.execute(
                "UPDATE recording_sessions SET lease_until_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND track = ? AND epoch = ? AND status = 'active' "
                "AND lease_owner = ? AND lease_until_ms > ?",
                (
                    now_ms + lease_ms,
                    now_ms,
                    meeting_id,
                    track,
                    epoch,
                    lease_owner,
                    now_ms,
                ),
            )
        return result.rowcount == 1

    def abort_recording_setup(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        lease_owner: str,
        capture_generation: int,
        now_ms: int,
    ) -> dict[str, Any] | None:
        """Release only the exact capture lease whose writer setup failed."""

        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        lease_owner = _required(lease_owner, "lease_owner")
        epoch = int(epoch)
        capture_generation = int(capture_generation)
        now_ms = max(0, int(now_ms))
        if epoch < 0 or capture_generation <= 0:
            raise ValueError("recording setup identity is invalid")

        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? "
                "AND epoch = ? AND status = 'active' AND capture_generation = ? "
                "AND lease_owner = ?",
                (
                    meeting_id,
                    track,
                    epoch,
                    capture_generation,
                    lease_owner,
                ),
            ).fetchone()
            if row is None:
                return None
            interrupted_id = self._interrupt_recording_row_locked(
                row,
                now_ms=now_ms,
                error_class="recording_setup_failed",
            )
            if interrupted_id is None:
                return None
            current = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
        return self._recording_session_dict(current)

    def fail_recording_track(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        error_class: str,
        now_ms: int,
    ) -> dict[str, Any]:
        """Fail one input track without misrepresenting the other track as failed."""

        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        epoch = int(epoch)
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        if epoch < 0:
            raise ValueError("recording epoch must be non-negative")
        if len(error_class) > 128 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", error_class):
            raise ValueError("recording error_class is invalid")

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            if row is None:
                raise KeyError(f"recording session not found: {meeting_id}/{track}/{epoch}")
            if row["status"] == "ready":
                raise RuntimeError("a ready recording track cannot be overwritten as failed")
            if row["status"] == "failed" and row["error_class"] == error_class:
                return self._recording_session_dict(row)
            self._conn.execute(
                "UPDATE recording_sessions SET status = 'failed', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = ?, completed_at_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (error_class, now_ms, now_ms, meeting_id, track, epoch),
            )
            failed_row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            failed = self._recording_session_dict(failed_row)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="recording.track.failed",
                aggregate_type="recording_session",
                aggregate_id=f"{track}:{epoch}",
                occurred_at_ms=now_ms,
                idempotency_key=f"recording.track.failed:{track}:{epoch}:{error_class}",
                payload=failed,
                correlation_id=meeting_id,
            )
        return failed

    def seal_recording_and_enqueue_export(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        lease_owner: str,
        output_relative_path: str,
        expected_journal_sha256: str | None = None,
        interrupted: bool,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        lease_owner = _required(lease_owner, "lease_owner")
        output_relative_path = _required(output_relative_path, "output_relative_path")
        epoch = int(epoch)
        now_ms = max(0, int(now_ms))
        if epoch < 0:
            raise ValueError("recording epoch must be non-negative")

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            existing = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            if existing is None:
                raise KeyError(f"recording session not found: {meeting_id}/{track}/{epoch}")
            aggregate = self._recording_aggregate_locked(meeting_id, track, epoch)
            aggregate_journal = str(aggregate["journal_sha256"])
            expected_journal = str(expected_journal_sha256 or "").strip() or None
            if existing["status"] != "active":
                terminal_journal = str(existing["journal_sha256"] or aggregate_journal)
                candidate_journal = expected_journal or aggregate_journal
                if candidate_journal != terminal_journal:
                    raise RuntimeError("terminal recording journal does not match the late seal")
                export_row = self._conn.execute(
                    "SELECT * FROM recording_exports WHERE meeting_id = ? AND track = ? AND epoch = ?",
                    (meeting_id, track, epoch),
                ).fetchone()
                return {
                    "recording": self._recording_session_dict(existing),
                    "export": (self._recording_export_dict(export_row) if export_row is not None else None),
                }
            if existing["lease_owner"] != lease_owner or int(existing["lease_until_ms"] or 0) <= now_ms:
                raise RuntimeError("recording lease was lost before sealing")
            if expected_journal is not None and expected_journal != aggregate_journal:
                raise RuntimeError("recording journal changed before sealing")
            empty_recording = aggregate["chunk_count"] <= 0
            status = "failed" if empty_recording else "interrupted" if interrupted else "sealed"
            self._conn.execute(
                "UPDATE recording_sessions SET status = ?, chunk_count = ?, sample_count = ?, "
                "duration_ms = ?, file_size_bytes = ?, journal_sha256 = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, "
                "output_relative_path = ?, error_class = ?, sealed_at_ms = COALESCE(sealed_at_ms, ?), "
                "updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ? "
                "AND status = 'active'",
                (
                    status,
                    aggregate["chunk_count"],
                    aggregate["sample_count"],
                    aggregate["duration_ms"],
                    aggregate["file_size_bytes"],
                    aggregate["journal_sha256"],
                    output_relative_path,
                    "no_audio_chunks" if empty_recording else None,
                    now_ms,
                    now_ms,
                    meeting_id,
                    track,
                    epoch,
                ),
            )
            if interrupted:
                self._conn.execute(
                    "UPDATE meetings SET state = CASE WHEN state = 'live' THEN 'interrupted' ELSE state END, "
                    "revision = revision + CASE WHEN state = 'live' THEN 1 ELSE 0 END, "
                    "updated_at_ms = ? WHERE id = ?",
                    (now_ms, meeting_id),
                )
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
            recording = self._recording_session_dict(row)
            event_key = (
                f"recording.sealed:{track}:{epoch}:generation:"
                f"{recording['capture_generation']}:{aggregate['journal_sha256']}:"
                f"{int(interrupted)}"
            )
            if (
                self._conn.execute(
                    "SELECT 1 FROM meeting_events WHERE meeting_id = ? AND idempotency_key = ?",
                    (meeting_id, event_key),
                ).fetchone()
                is None
            ):
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type=(
                        "recording.failed"
                        if empty_recording
                        else "recording.interrupted"
                        if interrupted
                        else "recording.sealed"
                    ),
                    aggregate_type="recording_session",
                    aggregate_id=f"{track}:{epoch}",
                    occurred_at_ms=now_ms,
                    idempotency_key=event_key,
                    payload=recording,
                    correlation_id=meeting_id,
                )
            export = (
                None
                if empty_recording
                else self._enqueue_recording_export_locked(
                    recording=recording,
                    now_ms=now_ms,
                )
            )
        return {"recording": recording, "export": export}

    def _recording_aggregate_locked(
        self,
        meeting_id: str,
        track: str,
        epoch: int,
    ) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
            "AND status = 'committed' ORDER BY chunk_seq",
            (meeting_id, track, epoch),
        ).fetchall()
        return {
            "chunk_count": len(rows),
            "sample_count": sum(int(row["sample_count"]) for row in rows),
            "duration_ms": sum(int(row["duration_ms"]) for row in rows),
            "file_size_bytes": sum(int(row["file_size_bytes"]) for row in rows),
            "journal_sha256": audio_chunk_journal_sha256([self._audio_chunk_dict(row) for row in rows]),
        }

    def _enqueue_recording_export_locked(
        self,
        *,
        recording: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = str(recording["meeting_id"])
        track = str(recording["track"])
        epoch = int(recording["epoch"])
        chunk_count = int(recording["chunk_count"])
        sample_count = int(recording["sample_count"])
        journal_sha256 = _required(str(recording.get("journal_sha256") or ""), "journal_sha256")
        if chunk_count <= 0 or sample_count <= 0:
            raise ValueError("recording export requires committed audio")
        export_id = _stable_id("recording_export", meeting_id, track, str(epoch))
        existing = self._conn.execute(
            "SELECT * FROM recording_exports WHERE id = ?",
            (export_id,),
        ).fetchone()
        changed = existing is None or (
            int(existing["input_chunk_count"]) != chunk_count
            or int(existing["input_sample_count"]) != sample_count
            or str(existing["input_journal_sha256"] or "") != journal_sha256
            or existing["output_relative_path"] != recording["output_relative_path"]
        )
        if existing is None:
            self._conn.execute(
                "INSERT INTO recording_exports ("
                "id, meeting_id, track, epoch, status, output_relative_path, "
                "input_chunk_count, input_sample_count, input_journal_sha256, attempts, max_attempts, "
                "next_attempt_at_ms, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, 0, 3, ?, ?, ?)",
                (
                    export_id,
                    meeting_id,
                    track,
                    epoch,
                    recording["output_relative_path"],
                    chunk_count,
                    sample_count,
                    journal_sha256,
                    now_ms,
                    now_ms,
                    now_ms,
                ),
            )
        elif changed:
            if existing["status"] == "running" and int(existing["lease_until_ms"] or 0) > now_ms:
                raise RuntimeError("recording export is already running for an older journal revision")
            self._conn.execute(
                "UPDATE recording_exports SET status = 'pending', output_relative_path = ?, "
                "input_chunk_count = ?, input_sample_count = ?, input_journal_sha256 = ?, "
                "attempts = 0, lease_owner = NULL, "
                "lease_until_ms = NULL, next_attempt_at_ms = ?, output_json = NULL, error_class = NULL, "
                "completed_at_ms = NULL, updated_at_ms = ? WHERE id = ?",
                (
                    recording["output_relative_path"],
                    chunk_count,
                    sample_count,
                    journal_sha256,
                    now_ms,
                    now_ms,
                    export_id,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM recording_exports WHERE id = ?",
            (export_id,),
        ).fetchone()
        export = self._recording_export_dict(row)
        if existing is None or changed:
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="recording.export.queued",
                aggregate_type="recording_export",
                aggregate_id=export_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"recording.export.queued:{track}:{epoch}:{journal_sha256}",
                payload=export,
                correlation_id=meeting_id,
            )
        return export

    def record_audio_chunk(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        chunk_seq: int,
        relative_path: str,
        sha256: str,
        sample_rate_hz: int,
        sample_count: int,
        duration_ms: int,
        file_size_bytes: int,
        now_ms: int,
        captured_at_ms: int | None = None,
        source_sequence_start: int | None = None,
        source_sequence_end: int | None = None,
        source_timestamp_start_ms: int | None = None,
        source_timestamp_end_ms: int | None = None,
        lease_owner: str | None = None,
        lease_ms: int | None = None,
        expected_capture_generation: int | None = None,
        require_lease_expired_at_ms: int | None = None,
        expected_capture_lease_owner: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        relative_path = _required(relative_path, "relative_path")
        sha256 = _required(sha256, "sha256")
        epoch = int(epoch)
        chunk_seq = int(chunk_seq)
        sample_rate_hz = int(sample_rate_hz)
        sample_count = int(sample_count)
        duration_ms = int(duration_ms)
        file_size_bytes = int(file_size_bytes)
        now_ms = max(0, int(now_ms))
        normalized_captured_at_ms = max(0, int(captured_at_ms)) if captured_at_ms is not None else None
        source_range = self._normalize_audio_chunk_source_range(
            source_sequence_start=source_sequence_start,
            source_sequence_end=source_sequence_end,
            source_timestamp_start_ms=source_timestamp_start_ms,
            source_timestamp_end_ms=source_timestamp_end_ms,
        )
        normalized_lease_owner = str(lease_owner or "").strip() or None
        normalized_lease_ms = int(lease_ms or 0)
        recovery_generation = int(expected_capture_generation) if expected_capture_generation is not None else None
        recovery_expired_at_ms = (
            max(0, int(require_lease_expired_at_ms)) if require_lease_expired_at_ms is not None else None
        )
        recovery_lease_owner = str(expected_capture_lease_owner or "").strip() or None
        if epoch < 0 or chunk_seq < 0:
            raise ValueError("audio epoch and chunk_seq must be non-negative")
        if min(sample_rate_hz, sample_count, duration_ms, file_size_bytes) <= 0:
            raise ValueError("audio chunk dimensions must be positive")
        if (normalized_lease_owner is None) != (normalized_lease_ms <= 0):
            raise ValueError("lease_owner and positive lease_ms must be provided together")
        if recovery_generation is None and (recovery_expired_at_ms is not None or recovery_lease_owner is not None):
            raise ValueError("recording recovery fence requires expected_capture_generation")
        if recovery_generation is not None and ((recovery_expired_at_ms is None) == (recovery_lease_owner is None)):
            raise ValueError("recording recovery requires exactly one lease-expiry or lease-owner fence")
        if recovery_generation is not None and recovery_generation <= 0:
            raise ValueError("expected_capture_generation must be positive")

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if recovery_generation is not None:
                recovery_lease = self._conn.execute(
                    "SELECT status, capture_generation, lease_owner, lease_until_ms "
                    "FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                    (meeting_id, track, epoch),
                ).fetchone()
                if (
                    recovery_lease is None
                    or recovery_lease["status"] != "active"
                    or int(recovery_lease["capture_generation"]) != recovery_generation
                    or (
                        recovery_expired_at_ms is not None
                        and int(recovery_lease["lease_until_ms"] or 0) > recovery_expired_at_ms
                    )
                    or (recovery_lease_owner is not None and recovery_lease["lease_owner"] != recovery_lease_owner)
                ):
                    raise RecordingRecoveryConflict("recording capture changed after the recovery scan")
            self._conn.execute(
                "INSERT INTO meetings ("
                "id, state, started_at_ms, latest_seq, revision, created_at_ms, updated_at_ms"
                ") VALUES (?, 'live', ?, 0, 1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET "
                "state = CASE WHEN meetings.state = 'ended' THEN 'ended' ELSE 'live' END, "
                "updated_at_ms = excluded.updated_at_ms",
                (meeting_id, now_ms, now_ms, now_ms),
            )
            if normalized_captured_at_ms is None:
                recording_clock = self._conn.execute(
                    "SELECT started_at_ms FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                    (meeting_id, track, epoch),
                ).fetchone()
                if recording_clock is not None:
                    timeline_start_ms = int(recording_clock["started_at_ms"])
                else:
                    meeting_clock = self._conn.execute(
                        "SELECT started_at_ms FROM meetings WHERE id = ?",
                        (meeting_id,),
                    ).fetchone()
                    timeline_start_ms = int(meeting_clock["started_at_ms"] or now_ms)
                prior_duration_ms = int(
                    self._conn.execute(
                        "SELECT COALESCE(SUM(duration_ms), 0) FROM audio_chunks "
                        "WHERE meeting_id = ? AND track = ? AND epoch = ? AND chunk_seq < ?",
                        (meeting_id, track, epoch, chunk_seq),
                    ).fetchone()[0]
                )
                normalized_captured_at_ms = timeline_start_ms + prior_duration_ms
            if normalized_lease_owner is not None:
                lease = self._conn.execute(
                    "SELECT status, lease_owner, lease_until_ms FROM recording_sessions "
                    "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                    (meeting_id, track, epoch),
                ).fetchone()
                if lease is None:
                    raise KeyError(f"recording session not found: {meeting_id}/{track}/{epoch}")
                if (
                    lease["status"] != "active"
                    or lease["lease_owner"] != normalized_lease_owner
                    or int(lease["lease_until_ms"] or 0) <= now_ms
                ):
                    raise RuntimeError("recording lease was lost before committing audio")
            existing = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? AND chunk_seq = ?",
                (meeting_id, track, epoch, chunk_seq),
            ).fetchone()
            values = {
                "relative_path": relative_path,
                "sha256": sha256,
                "sample_rate_hz": sample_rate_hz,
                "sample_count": sample_count,
                "duration_ms": duration_ms,
                "file_size_bytes": file_size_bytes,
                "captured_at_ms": normalized_captured_at_ms,
                **source_range,
            }
            if existing is not None:
                conflicts = {
                    field: (existing[field], value) for field, value in values.items() if existing[field] != value
                }
                if conflicts:
                    raise ValueError(f"audio chunk was retried with conflicting content: {conflicts}")
                return self._audio_chunk_dict(existing)
            self._conn.execute(
                "INSERT INTO audio_chunks ("
                "meeting_id, track, epoch, chunk_seq, relative_path, sha256, sample_rate_hz, "
                "sample_count, duration_ms, file_size_bytes, status, captured_at_ms, created_at_ms, "
                "source_sequence_start, source_sequence_end, source_timestamp_start_ms, "
                "source_timestamp_end_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'committed', ?, ?, ?, ?, ?, ?)",
                (
                    meeting_id,
                    track,
                    epoch,
                    chunk_seq,
                    relative_path,
                    sha256,
                    sample_rate_hz,
                    sample_count,
                    duration_ms,
                    file_size_bytes,
                    normalized_captured_at_ms,
                    now_ms,
                    source_range["source_sequence_start"],
                    source_range["source_sequence_end"],
                    source_range["source_timestamp_start_ms"],
                    source_range["source_timestamp_end_ms"],
                ),
            )
            aggregate = self._recording_aggregate_locked(meeting_id, track, epoch)
            self._conn.execute(
                "UPDATE recording_sessions SET chunk_count = ?, sample_count = ?, "
                "duration_ms = ?, file_size_bytes = ?, journal_sha256 = ?, "
                "lease_until_ms = CASE WHEN ? IS NULL THEN lease_until_ms ELSE ? END, "
                "updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (
                    aggregate["chunk_count"],
                    aggregate["sample_count"],
                    aggregate["duration_ms"],
                    aggregate["file_size_bytes"],
                    aggregate["journal_sha256"],
                    normalized_lease_owner,
                    now_ms + normalized_lease_ms,
                    now_ms,
                    meeting_id,
                    track,
                    epoch,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? AND chunk_seq = ?",
                (meeting_id, track, epoch, chunk_seq),
            ).fetchone()
            chunk = self._audio_chunk_dict(row)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="recording.chunk.committed",
                aggregate_type="audio_chunk",
                aggregate_id=f"{track}:{epoch}:{chunk_seq}",
                occurred_at_ms=now_ms,
                idempotency_key=f"recording.chunk:{track}:{epoch}:{chunk_seq}",
                payload=chunk,
                correlation_id=meeting_id,
            )
        return chunk

    def recover_interrupted_recordings(self, *, now_ms: int) -> list[str]:
        """Mark meetings left live by a previous backend process as interrupted."""

        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            meeting_ids = [
                str(row["id"])
                for row in self._conn.execute("SELECT id FROM meetings WHERE state = 'live' ORDER BY id").fetchall()
            ]
            for meeting_id in meeting_ids:
                self._conn.execute(
                    "UPDATE meetings SET state = 'interrupted', revision = revision + 1, "
                    "updated_at_ms = ? WHERE id = ? AND state = 'live'",
                    (now_ms, meeting_id),
                )
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="recording.interrupted",
                    aggregate_type="meeting",
                    aggregate_id=meeting_id,
                    occurred_at_ms=now_ms,
                    idempotency_key=f"recording.interrupted:{now_ms}",
                    payload={
                        "meeting_id": meeting_id,
                        "state": "interrupted",
                        "recoverable": True,
                    },
                    correlation_id=meeting_id,
                )
        return meeting_ids

    def claim_next_recording_export(
        self,
        *,
        worker_id: str,
        now_ms: int,
        lease_ms: int,
    ) -> dict[str, Any] | None:
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._write_transaction():
            self._recover_expired_recording_export_leases_locked(now_ms)
            candidate = self._conn.execute(
                "SELECT id FROM recording_exports "
                "WHERE status IN ('pending', 'retry_wait') AND next_attempt_at_ms <= ? "
                "AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_exports.meeting_id) "
                "ORDER BY next_attempt_at_ms, created_at_ms, id LIMIT 1",
                (now_ms,),
            ).fetchone()
            if candidate is None:
                return None
            result = self._conn.execute(
                "UPDATE recording_exports SET status = 'running', attempts = attempts + 1, "
                "lease_owner = ?, lease_until_ms = ?, error_class = NULL, updated_at_ms = ? "
                "WHERE id = ? AND status IN ('pending', 'retry_wait') "
                "AND next_attempt_at_ms <= ? AND attempts < max_attempts "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_exports.meeting_id)",
                (worker_id, now_ms + lease_ms, now_ms, candidate["id"], now_ms),
            )
            if result.rowcount != 1:
                return None
            self._conn.execute(
                "UPDATE recording_sessions SET status = 'exporting', updated_at_ms = ? "
                "WHERE (meeting_id, track, epoch) = ("
                "SELECT meeting_id, track, epoch FROM recording_exports WHERE id = ?)",
                (now_ms, candidate["id"]),
            )
            row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (candidate["id"],),
            ).fetchone()
        return self._recording_export_dict(row)

    def heartbeat_recording_export(
        self,
        *,
        export_id: str,
        worker_id: str,
        now_ms: int,
        lease_ms: int,
    ) -> bool:
        export_id = _required(export_id, "export_id")
        worker_id = _required(worker_id, "worker_id")
        now_ms = max(0, int(now_ms))
        lease_ms = int(lease_ms)
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE recording_exports SET lease_until_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (now_ms + lease_ms, now_ms, export_id, worker_id, now_ms),
            )
        return result.rowcount == 1

    def complete_recording_export(
        self,
        *,
        export_id: str,
        worker_id: str,
        output: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any] | None:
        export_id = _required(export_id, "export_id")
        worker_id = _required(worker_id, "worker_id")
        output_sha256 = _required(str(output.get("sha256") or ""), "output.sha256")
        output_file_size_bytes = int(output.get("file_size_bytes") or 0)
        if output_file_size_bytes <= 0:
            raise ValueError("output.file_size_bytes must be positive")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE recording_exports SET status = 'succeeded', output_json = ?, "
                "lease_owner = NULL, lease_until_ms = NULL, error_class = NULL, "
                "completed_at_ms = ?, updated_at_ms = ? "
                "WHERE id = ? AND status = 'running' AND lease_owner = ? AND lease_until_ms > ?",
                (_json_dump(output), now_ms, now_ms, export_id, worker_id, now_ms),
            )
            if result.rowcount != 1:
                return None
            export_row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (export_id,),
            ).fetchone()
            output_relative_path = str(output.get("relative_path") or export_row["output_relative_path"])
            if output.get("relative_path") is not None:
                chunk_rows = self._conn.execute(
                    "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
                    "AND status = 'committed' ORDER BY chunk_seq",
                    (export_row["meeting_id"], export_row["track"], int(export_row["epoch"])),
                ).fetchall()
                layout = resolve_realtime_recording_layout(
                    recording=dict(export_row), chunks=[self._audio_chunk_dict(chunk) for chunk in chunk_rows],
                )
                if output_relative_path != layout["output_relative_path"]:
                    raise ValueError("recording export output does not match its journal layout")
                self._conn.execute(
                    "UPDATE recording_exports SET output_relative_path = ? WHERE id = ?",
                    (output_relative_path, export_id),
                )
            self._conn.execute(
                "UPDATE recording_sessions SET status = 'ready', output_relative_path = ?, output_sha256 = ?, "
                "output_file_size_bytes = ?, error_class = NULL, completed_at_ms = ?, "
                "updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (
                    output_relative_path,
                    output_sha256,
                    output_file_size_bytes,
                    now_ms,
                    now_ms,
                    export_row["meeting_id"],
                    export_row["track"],
                    int(export_row["epoch"]),
                ),
            )
            recording_row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (export_row["meeting_id"], export_row["track"], int(export_row["epoch"])),
            ).fetchone()
            recording = self._recording_session_dict(recording_row)
            self._append_event_locked(
                meeting_id=str(export_row["meeting_id"]),
                event_type="recording.export.ready",
                aggregate_type="recording_export",
                aggregate_id=export_id,
                occurred_at_ms=now_ms,
                idempotency_key=(f"recording.export.ready:{export_id}:{export_row['input_journal_sha256']}"),
                payload={"recording": recording, "output": dict(output)},
                correlation_id=str(export_row["meeting_id"]),
            )
            completed_row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (export_id,),
            ).fetchone()
        return self._recording_export_dict(completed_row)

    def retry_failed_recording_export(
        self, *, export_id: str, expected_journal_sha256: str, now_ms: int,
    ) -> dict[str, Any]:
        """Explicitly retry one failed immutable journal, retaining the failure audit."""
        export_id = _required(export_id, "export_id")
        expected_journal_sha256 = _required(expected_journal_sha256, "expected_journal_sha256")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            job = self._conn.execute("SELECT * FROM recording_exports WHERE id = ?", (export_id,)).fetchone()
            if job is None:
                raise KeyError("recording export not found")
            self._raise_if_tombstoned_locked(str(job["meeting_id"]))
            if job["status"] != "failed":
                raise RuntimeError("only a failed recording export can be explicitly retried")
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (job["meeting_id"], job["track"], int(job["epoch"])),
            ).fetchone()
            if row is None or row["status"] != "failed":
                raise RuntimeError("recording capture changed after its export failure")
            aggregate = self._recording_aggregate_locked(str(job["meeting_id"]), str(job["track"]), int(job["epoch"]))
            if (expected_journal_sha256 != job["input_journal_sha256"]
                    or aggregate["journal_sha256"] != expected_journal_sha256
                    or aggregate["chunk_count"] != int(job["input_chunk_count"])
                    or aggregate["sample_count"] != int(job["input_sample_count"])):
                raise ValueError("recording journal changed before explicit retry")
            chunks = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
                "AND status = 'committed' ORDER BY chunk_seq",
                (job["meeting_id"], job["track"], int(job["epoch"])),
            ).fetchall()
            layout = resolve_realtime_recording_layout(
                recording=self._recording_session_dict(row), chunks=[self._audio_chunk_dict(chunk) for chunk in chunks],
            )
            self._conn.execute(
                "UPDATE recording_exports SET status = 'pending', attempts = 0, lease_owner = NULL, "
                "lease_until_ms = NULL, next_attempt_at_ms = ?, completed_at_ms = NULL, error_class = NULL, "
                "output_json = NULL, output_relative_path = ?, updated_at_ms = ? WHERE id = ?",
                (now_ms, layout["output_relative_path"], now_ms, export_id),
            )
            self._conn.execute(
                "UPDATE recording_sessions SET status = 'sealed', error_class = NULL, output_relative_path = ?, "
                "completed_at_ms = NULL, updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (layout["output_relative_path"], now_ms, job["meeting_id"], job["track"], int(job["epoch"])),
            )
            self._append_event_locked(
                meeting_id=str(job["meeting_id"]), event_type="recording.export.retry_requested",
                aggregate_type="recording_export", aggregate_id=export_id, occurred_at_ms=now_ms,
                idempotency_key=f"recording.export.retry_requested:{export_id}:{now_ms}",
                payload={"export_id": export_id, "previous_error_class": job["error_class"],
                         "previous_attempts": int(job["attempts"]), "journal_sha256": expected_journal_sha256,
                         "output_relative_path": layout["output_relative_path"]},
                correlation_id=str(job["meeting_id"]),
            )
            pending = self._conn.execute("SELECT * FROM recording_exports WHERE id = ?", (export_id,)).fetchone()
        return self._recording_export_dict(pending)

    def retry_recording_export(
        self,
        *,
        export_id: str,
        worker_id: str,
        error_class: str,
        next_attempt_at_ms: int,
        now_ms: int,
    ) -> dict[str, Any] | None:
        export_id = _required(export_id, "export_id")
        worker_id = _required(worker_id, "worker_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        next_attempt_at_ms = max(now_ms, int(next_attempt_at_ms))
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE recording_exports SET "
                "status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'retry_wait' END, "
                "next_attempt_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "error_class = ?, completed_at_ms = CASE WHEN attempts >= max_attempts THEN ? ELSE NULL END, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running' AND lease_owner = ? "
                "AND lease_until_ms > ?",
                (
                    next_attempt_at_ms,
                    error_class,
                    now_ms,
                    now_ms,
                    export_id,
                    worker_id,
                    now_ms,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute(
                "SELECT * FROM recording_exports WHERE id = ?",
                (export_id,),
            ).fetchone()
            self._conn.execute(
                "UPDATE recording_sessions SET status = ?, error_class = ?, updated_at_ms = ? "
                "WHERE (meeting_id, track, epoch) = (?, ?, ?)",
                (
                    "failed" if row["status"] == "failed" else "sealed",
                    error_class,
                    now_ms,
                    row["meeting_id"],
                    row["track"],
                    int(row["epoch"]),
                ),
            )
        return self._recording_export_dict(row)

    def recover_expired_recording_export_leases(self, *, now_ms: int) -> int:
        with self._write_transaction():
            return self._recover_expired_recording_export_leases_locked(max(0, int(now_ms)))

    def _recover_expired_recording_export_leases_locked(self, now_ms: int) -> int:
        rows = self._conn.execute(
            "SELECT * FROM recording_exports WHERE status = 'running' "
            "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ?",
            (now_ms,),
        ).fetchall()
        for row in rows:
            terminal = int(row["attempts"]) >= int(row["max_attempts"])
            self._conn.execute(
                "UPDATE recording_exports SET status = ?, lease_owner = NULL, lease_until_ms = NULL, "
                "next_attempt_at_ms = ?, error_class = 'lease_expired', "
                "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running'",
                (
                    "failed" if terminal else "retry_wait",
                    now_ms,
                    now_ms if terminal else None,
                    now_ms,
                    row["id"],
                ),
            )
            self._conn.execute(
                "UPDATE recording_sessions SET status = ?, error_class = 'lease_expired', updated_at_ms = ? "
                "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (
                    "failed" if terminal else "sealed",
                    now_ms,
                    row["meeting_id"],
                    row["track"],
                    int(row["epoch"]),
                ),
            )
        return len(rows)

    def recover_expired_recording_leases(self, *, now_ms: int) -> list[str]:
        """Recover only capture sessions whose durable lease has expired."""

        now_ms = max(0, int(now_ms))
        recovered_meeting_ids: list[str] = []
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE status = 'active' "
                "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ? "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_sessions.meeting_id) "
                "ORDER BY meeting_id, track, epoch",
                (now_ms,),
            ).fetchall()
            for row in rows:
                meeting_id = self._interrupt_recording_row_locked(
                    row,
                    now_ms=now_ms,
                    error_class="capture_lease_expired",
                )
                if meeting_id is not None and meeting_id not in recovered_meeting_ids:
                    recovered_meeting_ids.append(meeting_id)
        return recovered_meeting_ids

    def recover_abandoned_recording_leases(
        self,
        *,
        expected_recordings: list[Mapping[str, Any]],
        now_ms: int,
    ) -> list[str]:
        """Interrupt exact capture generations abandoned by a prior runtime."""

        now_ms = max(0, int(now_ms))
        recovered_meeting_ids: list[str] = []
        with self._write_transaction():
            for expected in expected_recordings:
                meeting_id = _required(str(expected.get("meeting_id") or ""), "meeting_id")
                track = _required(str(expected.get("track") or ""), "track")
                lease_owner = _required(
                    str(expected.get("lease_owner") or ""),
                    "lease_owner",
                )
                epoch = int(expected.get("epoch") or 0)
                capture_generation = int(expected.get("capture_generation") or 0)
                if epoch < 0 or capture_generation <= 0:
                    raise ValueError("recording recovery identity is invalid")
                row = self._conn.execute(
                    "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? "
                    "AND epoch = ? AND status = 'active' AND capture_generation = ? "
                    "AND lease_owner = ? AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                    "WHERE t.meeting_id = recording_sessions.meeting_id)",
                    (meeting_id, track, epoch, capture_generation, lease_owner),
                ).fetchone()
                if row is None:
                    continue
                recovered_id = self._interrupt_recording_row_locked(
                    row,
                    now_ms=now_ms,
                    error_class="runtime_restarted",
                )
                if recovered_id is not None and recovered_id not in recovered_meeting_ids:
                    recovered_meeting_ids.append(recovered_id)
        return recovered_meeting_ids

    def _interrupt_recording_row_locked(
        self,
        row: sqlite3.Row,
        *,
        now_ms: int,
        error_class: str,
    ) -> str | None:
        meeting_id = str(row["meeting_id"])
        updated = self._conn.execute(
            "UPDATE recording_sessions SET status = 'interrupted', lease_owner = NULL, "
            "lease_until_ms = NULL, error_class = ?, sealed_at_ms = ?, updated_at_ms = ? "
            "WHERE meeting_id = ? AND track = ? AND epoch = ? AND status = 'active' "
            "AND capture_generation = ? AND lease_owner = ?",
            (
                error_class,
                now_ms,
                now_ms,
                meeting_id,
                row["track"],
                int(row["epoch"]),
                int(row["capture_generation"]),
                row["lease_owner"],
            ),
        )
        if updated.rowcount != 1:
            return None
        self._conn.execute(
            "UPDATE meetings SET state = CASE WHEN state = 'live' THEN 'interrupted' ELSE state END, "
            "revision = revision + CASE WHEN state = 'live' THEN 1 ELSE 0 END, "
            "updated_at_ms = ? WHERE id = ?",
            (now_ms, meeting_id),
        )
        updated_row = self._conn.execute(
            "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (meeting_id, row["track"], int(row["epoch"])),
        ).fetchone()
        recording = self._recording_session_dict(updated_row)
        if int(recording["chunk_count"]) > 0:
            chunk_rows = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? "
                "AND status = 'committed' ORDER BY chunk_seq",
                (meeting_id, row["track"], int(row["epoch"])),
            ).fetchall()
            layout = resolve_realtime_recording_layout(
                recording=recording, chunks=[self._audio_chunk_dict(chunk) for chunk in chunk_rows],
            )
            recording["output_relative_path"] = layout["output_relative_path"]
            self._conn.execute(
                "UPDATE recording_sessions SET output_relative_path = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (layout["output_relative_path"], meeting_id, row["track"], int(row["epoch"])),
            )
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type="recording.interrupted",
            aggregate_type="recording_session",
            aggregate_id=f"{row['track']}:{int(row['epoch'])}",
            occurred_at_ms=now_ms,
            idempotency_key=(
                f"recording.interrupted:{row['track']}:{int(row['epoch'])}:"
                f"generation:{int(row['capture_generation'])}:"
                f"{recording.get('journal_sha256') or 'empty'}"
            ),
            payload={**recording, "recoverable": True},
            correlation_id=meeting_id,
        )
        if int(recording["chunk_count"]) > 0:
            self._enqueue_recording_export_locked(recording=recording, now_ms=now_ms)
        return meeting_id

    def list_active_recording_sessions(self) -> list[dict[str, Any]]:
        """Return active captures so a fresh packaged runtime can fence its predecessor."""

        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE status = 'active' "
                "AND lease_owner IS NOT NULL AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_sessions.meeting_id) "
                "ORDER BY meeting_id, track, epoch"
            ).fetchall()
        return [self._recording_session_dict(row) for row in rows]

    def list_expired_recording_sessions(self, *, now_ms: int) -> list[dict[str, Any]]:
        """Return capture leases eligible for journal reconciliation and recovery."""

        now_ms = max(0, int(now_ms))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE status = 'active' "
                "AND lease_until_ms IS NOT NULL AND lease_until_ms <= ? "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t "
                "WHERE t.meeting_id = recording_sessions.meeting_id) "
                "ORDER BY meeting_id, track, epoch",
                (now_ms,),
            ).fetchall()
        return [self._recording_session_dict(row) for row in rows]

    def create_deletion_job(
        self,
        *,
        meeting_id: str,
        managed_paths: list[str],
        now_ms: int,
        deletion_scope: str = "all",
        requested_by: str = "user",
        retention_policy: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        deletion_scope = _validated_deletion_scope(deletion_scope)
        requested_by = _validated_deletion_trigger(requested_by)
        normalized_retention_policy = (
            _validated_retention_policy(retention_policy) if retention_policy is not None else None
        )
        if requested_by == "retention" and normalized_retention_policy not in RETENTION_POLICY_DAYS:
            raise ValueError("retention deletion requires an automatic retention policy")
        paths = _validated_managed_paths(
            meeting_id=meeting_id,
            deletion_scope=deletion_scope,
            managed_paths=managed_paths,
        )
        now_ms = max(0, int(now_ms))
        normalized_idempotency_key = _required(
            idempotency_key or f"meeting.delete:{deletion_scope}:{meeting_id}",
            "idempotency_key",
        )
        job_id = (
            _stable_id("delete", meeting_id)
            if deletion_scope == "all" and normalized_idempotency_key == f"meeting.delete:all:{meeting_id}"
            else _stable_id("delete", meeting_id, deletion_scope, normalized_idempotency_key)
        )
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE idempotency_key = ?",
                (normalized_idempotency_key,),
            ).fetchone()
            if existing is not None:
                expected_identity = {
                    "meeting_id": meeting_id,
                    "deletion_scope": deletion_scope,
                    "requested_by": requested_by,
                    "retention_policy": normalized_retention_policy,
                    "paths_json": _json_dump(paths),
                }
                conflicts = {
                    field: (existing[field], value)
                    for field, value in expected_identity.items()
                    if existing[field] != value
                }
                if conflicts:
                    raise ValueError(f"deletion idempotency key was reused with conflicting data: {conflicts}")
                return self._deletion_job_dict(existing)
            if deletion_scope == "all":
                self._conn.execute(
                    "INSERT OR IGNORE INTO meeting_tombstones ("
                    "meeting_id, deletion_job_id, created_at_ms) VALUES (?, ?, ?)",
                    (meeting_id, job_id, now_ms),
                )
            self._conn.execute(
                "INSERT INTO deletion_jobs ("
                "id, meeting_id, deletion_scope, requested_by, retention_policy, "
                "idempotency_key, status, paths_json, attempts, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, 0, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    deletion_scope,
                    requested_by,
                    normalized_retention_policy,
                    normalized_idempotency_key,
                    _json_dump(paths),
                    now_ms,
                    now_ms,
                ),
            )
            self._append_governance_audit_locked(
                event_type="data_deletion.requested",
                meeting_id=meeting_id,
                deletion_job_id=job_id,
                deletion_scope=deletion_scope,
                requested_by=requested_by,
                retention_policy=normalized_retention_policy,
                occurred_at_ms=now_ms,
                idempotency_key=f"data_deletion.requested:{normalized_idempotency_key}",
                payload={"managed_path_count": len(paths)},
            )
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._deletion_job_dict(row)

    def list_deletion_jobs(
        self,
        *,
        statuses: tuple[str, ...] | None = None,
        deletion_scopes: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if statuses:
            normalized = tuple(_required(status, "status") for status in statuses)
            invalid = sorted(set(normalized) - {"pending", "running", "completed", "failed"})
            if invalid:
                raise ValueError(f"unsupported deletion job statuses: {invalid}")
            clauses.append(f"status IN ({','.join('?' for _ in normalized)})")
            parameters.extend(normalized)
        if deletion_scopes:
            normalized_scopes = tuple(_validated_deletion_scope(scope) for scope in deletion_scopes)
            clauses.append(f"deletion_scope IN ({','.join('?' for _ in normalized_scopes)})")
            parameters.extend(normalized_scopes)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM deletion_jobs" + where + " ORDER BY created_at_ms, id",
                parameters,
            ).fetchall()
        return [self._deletion_job_dict(row) for row in rows]

    def get_deletion_job(self, job_id: str) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"deletion job not found: {job_id}")
        return self._deletion_job_dict(row)

    def mark_deletion_running(self, *, job_id: str, now_ms: int) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"deletion job not found: {job_id}")
            if existing["status"] in {"running", "completed"}:
                return self._deletion_job_dict(existing)
            result = self._conn.execute(
                "UPDATE deletion_jobs SET status = 'running', attempts = attempts + 1, "
                "updated_at_ms = ?, error_class = NULL WHERE id = ? "
                "AND status IN ('pending', 'failed')",
                (now_ms, job_id),
            )
            if result.rowcount != 1:
                raise KeyError(f"deletion job is not runnable: {job_id}")
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            self._append_governance_audit_locked(
                event_type="data_deletion.started",
                meeting_id=str(row["meeting_id"]),
                deletion_job_id=job_id,
                deletion_scope=str(row["deletion_scope"]),
                requested_by=str(row["requested_by"]),
                retention_policy=row["retention_policy"],
                occurred_at_ms=now_ms,
                idempotency_key=f"data_deletion.started:{job_id}:{int(row['attempts'])}",
                payload={"attempt": int(row["attempts"])},
            )
        return self._deletion_job_dict(row)

    def fail_deletion_job(
        self,
        *,
        job_id: str,
        error_class: str,
        now_ms: int,
    ) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        error_class = _required(error_class, "error_class")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"deletion job not found: {job_id}")
            if existing["status"] == "completed":
                return self._deletion_job_dict(existing)
            self._conn.execute(
                "UPDATE deletion_jobs SET status = 'failed', error_class = ?, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running'",
                (error_class, now_ms, job_id),
            )
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row["status"] == "failed":
                self._append_governance_audit_locked(
                    event_type="data_deletion.failed",
                    meeting_id=str(row["meeting_id"]),
                    deletion_job_id=job_id,
                    deletion_scope=str(row["deletion_scope"]),
                    requested_by=str(row["requested_by"]),
                    retention_policy=row["retention_policy"],
                    occurred_at_ms=now_ms,
                    idempotency_key=f"data_deletion.failed:{job_id}:{int(row['attempts'])}",
                    payload={"attempt": int(row["attempts"]), "error_class": error_class},
                )
        return self._deletion_job_dict(row)

    def _purge_derived_data_locked(self, meeting_id: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        counts["review_document_revisions"] = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM review_document_revisions WHERE document_id IN ("
                "SELECT document_id FROM review_documents WHERE meeting_id = ?) ",
                (meeting_id,),
            ).fetchone()[0]
        )
        for table in (
            "suggestions",
            "minutes",
            "approach_artifacts",
            "search_documents",
            "review_documents",
            "meeting_entities",
            "jobs",
            "speaker_attributions",
            "speaker_turns",
            "speaker_runs",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        result = self._conn.execute(
            "DELETE FROM meeting_events WHERE meeting_id = ? AND ("
            "aggregate_type IN ('suggestion', 'meeting_entity', 'meeting_intelligence', "
            "'review_document') OR type LIKE 'suggestion.%' OR "
            "type LIKE 'review_document.%' OR type IN ("
            "'meeting.topic.updated', 'meeting.open_question.updated', "
            "'meeting.decision.updated', 'meeting.action_item.updated', "
            "'meeting.risk.updated', 'meeting.intelligence.applied', "
            "'meeting.review_job.retry_requested', 'meeting.minutes.ready', "
            "'meeting.approach.ready', 'meeting.index.ready', "
            "'transcript.segment.speaker_revised'))",
            (meeting_id,),
        )
        counts["derived_events"] = int(result.rowcount)
        return counts

    def _purge_recording_data_locked(self, meeting_id: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in (
            "transcript_recovery_jobs",
            "recording_import_jobs",
            "recording_derivations",
            "recording_exports",
            "recording_sessions",
            "audio_chunks",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        result = self._conn.execute(
            "DELETE FROM meeting_events WHERE meeting_id = ? AND type LIKE 'recording.%'",
            (meeting_id,),
        )
        counts["recording_events"] = int(result.rowcount)
        return counts

    def _purge_transcript_data_locked(self, meeting_id: str) -> dict[str, int]:
        counts = self._purge_derived_data_locked(meeting_id)
        for table in (
            "transcript_recovery_jobs",
            "semantic_paragraph_checkpoints",
            "semantic_paragraphs",
            "asr_checkpoints",
            "speaker_attributions",
            "transcript_segments",
            "meeting_speakers",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        result = self._conn.execute(
            "DELETE FROM meeting_events WHERE meeting_id = ? AND type LIKE 'transcript.%'",
            (meeting_id,),
        )
        counts["transcript_events"] = int(result.rowcount)
        return counts

    def _purge_all_meeting_data_locked(self, meeting_id: str, *, now_ms: int | None = None) -> dict[str, int]:
        counts: dict[str, int] = {}
        linked_final_ids = [row[0] for row in self._conn.execute("SELECT document_id FROM review_documents WHERE meeting_id=?", (meeting_id,)).fetchall()]
        linked_entity_ids = [row[0] for row in self._conn.execute("SELECT entity_id FROM meeting_entities WHERE meeting_id=?", (meeting_id,)).fetchall()]
        timestamp = max(0, int(now_ms)) if now_ms is not None else int(time.time() * 1000)
        from .meeting_materials import delete_meeting_materials
        delete_meeting_materials(self._conn, meeting_id, timestamp)
        self._conn.execute("INSERT OR IGNORE INTO memory_exclusions(fingerprint,created_at_ms) "
                           "SELECT fingerprint,? FROM user_memories WHERE scope='meeting' AND scope_id=?", (timestamp, meeting_id))
        counts["user_memories"] = int(self._conn.execute("DELETE FROM user_memories WHERE scope='meeting' AND scope_id=?", (meeting_id,)).rowcount)
        counts["project_reconcile_jobs"] = int(self._conn.execute("SELECT COUNT(*) FROM project_reconcile_jobs WHERE meeting_id=?", (meeting_id,)).fetchone()[0])
        counts["review_document_revisions"] = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM review_document_revisions WHERE document_id IN ("
                "SELECT document_id FROM review_documents WHERE meeting_id = ?)",
                (meeting_id,),
            ).fetchone()[0]
        )
        for table in (
            "suggestions",
            "jobs",
            "transcript_recovery_jobs",
            "recording_import_jobs",
            "meeting_entities",
            "minutes",
            "approach_artifacts",
            "search_documents",
            "review_documents",
            "recording_derivations",
            "recording_exports",
            "recording_sessions",
            "audio_chunks",
            "semantic_paragraph_checkpoints",
            "semantic_paragraphs",
            "asr_checkpoints",
            "speaker_attributions",
            "speaker_turns",
            "speaker_runs",
            "transcript_segments",
            "meeting_speakers",
            "meeting_events",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        from .source_library_provenance import invalidate_bound_sources

        for source_id in linked_final_ids:
            invalidate_bound_sources(self._conn, "review_document", source_id, timestamp)
        for source_id in linked_entity_ids:
            invalidate_bound_sources(self._conn, "meeting_entity", source_id, timestamp, source_meeting_id=meeting_id)
        result = self._conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
        counts["meetings"] = int(result.rowcount)
        self._conn.execute("UPDATE project_reconcile_jobs SET result_proposal_id=NULL WHERE result_proposal_id IN "
                           "(SELECT id FROM project_change_proposals WHERE meeting_id=? AND status!='confirmed')", (meeting_id,))
        counts["project_change_proposals"] = int(self._conn.execute("DELETE FROM project_change_proposals WHERE meeting_id=? AND status!='confirmed'", (meeting_id,)).rowcount)
        return counts

    def complete_deletion_and_purge(
        self,
        *,
        job_id: str,
        now_ms: int,
        managed_path_results: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        normalized_path_results = {
            _required(path, "managed_path"): _required(status, "managed_path_status")
            for path, status in dict(managed_path_results or {}).items()
        }
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"deletion job not found: {job_id}")
            if row["status"] == "completed":
                return self._deletion_job_dict(row)
            meeting_id = str(row["meeting_id"])
            deletion_scope = _validated_deletion_scope(row["deletion_scope"])
            expected_managed_paths = set(json.loads(row["paths_json"]))
            unexpected_results = set(normalized_path_results) - expected_managed_paths
            if unexpected_results:
                raise ValueError(
                    f"managed_path_results contains paths outside the deletion job: {sorted(unexpected_results)}"
                )
            if deletion_scope == "recording":
                deleted_counts = self._purge_recording_data_locked(meeting_id)
            elif deletion_scope == "derived":
                deleted_counts = self._purge_derived_data_locked(meeting_id)
            elif deletion_scope == "transcript":
                deleted_counts = self._purge_transcript_data_locked(meeting_id)
            else:
                deleted_counts = self._purge_all_meeting_data_locked(meeting_id, now_ms=now_ms)
            if deletion_scope != "all":
                self._conn.execute(
                    "UPDATE meetings SET revision = revision + 1, updated_at_ms = ? WHERE id = ?",
                    (now_ms, meeting_id),
                )
            result_payload = {
                "deletion_scope": deletion_scope,
                "deleted_counts": deleted_counts,
                "managed_path_results": normalized_path_results,
            }
            self._conn.execute(
                "UPDATE deletion_jobs SET status = 'completed', error_class = NULL, "
                "result_json = ?, completed_at_ms = ?, updated_at_ms = ? WHERE id = ?",
                (_json_dump(result_payload), now_ms, now_ms, job_id),
            )
            self._append_governance_audit_locked(
                event_type="data_deletion.completed",
                meeting_id=meeting_id,
                deletion_job_id=job_id,
                deletion_scope=deletion_scope,
                requested_by=str(row["requested_by"]),
                retention_policy=row["retention_policy"],
                occurred_at_ms=now_ms,
                idempotency_key=f"data_deletion.completed:{job_id}",
                payload=result_payload,
            )
            completed = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._deletion_job_dict(completed)

    def get_data_governance_settings(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT retention_policy, updated_at_ms FROM data_governance_settings WHERE id = 1"
            ).fetchone()
        if row is None:
            return {"retention_policy": DEFAULT_RETENTION_POLICY, "updated_at_ms": 0}
        return {
            "retention_policy": str(row["retention_policy"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def get_retention_policy(self) -> str:
        return str(self.get_data_governance_settings()["retention_policy"])

    def set_retention_policy(
        self,
        *,
        retention_policy: str,
        now_ms: int,
        requested_by: str = "user",
    ) -> dict[str, Any]:
        retention_policy = _validated_retention_policy(retention_policy)
        requested_by = _validated_deletion_trigger(requested_by)
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT retention_policy, updated_at_ms FROM data_governance_settings WHERE id = 1"
            ).fetchone()
            previous_policy = str(row["retention_policy"]) if row is not None else DEFAULT_RETENTION_POLICY
            if previous_policy == retention_policy:
                return {
                    "retention_policy": retention_policy,
                    "updated_at_ms": int(row["updated_at_ms"]) if row is not None else 0,
                    "updated": False,
                }
            self._conn.execute(
                "INSERT INTO data_governance_settings (id, retention_policy, updated_at_ms) "
                "VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "retention_policy = excluded.retention_policy, "
                "updated_at_ms = excluded.updated_at_ms",
                (retention_policy, now_ms),
            )
            self._append_governance_audit_locked(
                event_type="retention_policy.updated",
                requested_by=requested_by,
                retention_policy=retention_policy,
                occurred_at_ms=now_ms,
                idempotency_key=(f"retention_policy.updated:{previous_policy}:{retention_policy}:{now_ms}"),
                payload={
                    "previous_policy": previous_policy,
                    "retention_policy": retention_policy,
                },
            )
        return {
            "retention_policy": retention_policy,
            "updated_at_ms": now_ms,
            "updated": True,
        }

    def list_data_governance_audit_events(
        self,
        *,
        meeting_id: str | None = None,
        deletion_job_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        limit = int(limit)
        if not 1 <= limit <= 1_000:
            raise ValueError("limit must be between 1 and 1000")
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            parameters.append(_required(meeting_id, "meeting_id"))
        if deletion_job_id is not None:
            clauses.append("deletion_job_id = ?")
            parameters.append(_required(deletion_job_id, "deletion_job_id"))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        parameters.append(limit)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM data_governance_audit_events" + where + " ORDER BY occurred_at_ms, rowid LIMIT ?",
                parameters,
            ).fetchall()
        return [self._data_governance_audit_dict(row) for row in rows]

    def list_meetings_due_for_retention(
        self,
        *,
        retention_policy: str,
        now_ms: int,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        retention_policy = _validated_retention_policy(retention_policy)
        if retention_policy not in RETENTION_POLICY_DAYS:
            return []
        now_ms = max(0, int(now_ms))
        limit = int(limit)
        if not 1 <= limit <= 5_000:
            raise ValueError("limit must be between 1 and 5000")
        cutoff_at_ms = now_ms - RETENTION_POLICY_DAYS[retention_policy] * 24 * 60 * 60 * 1_000
        with self._lock:
            rows = self._conn.execute(
                "SELECT *, COALESCE(ended_at_ms, updated_at_ms, created_at_ms) AS retention_anchor_ms "
                "FROM meetings WHERE state IN ('ended', 'interrupted') "
                "AND COALESCE(ended_at_ms, updated_at_ms, created_at_ms) <= ? "
                "AND NOT EXISTS (SELECT 1 FROM meeting_tombstones t WHERE t.meeting_id = meetings.id) "
                "ORDER BY retention_anchor_ms, id LIMIT ?",
                (cutoff_at_ms, limit),
            ).fetchall()
        return [
            {
                **self._meeting_dict(row),
                "retention_anchor_ms": int(row["retention_anchor_ms"]),
                "retention_cutoff_ms": cutoff_at_ms,
            }
            for row in rows
        ]

    def claim_retention_run(self, *, now_ms: int) -> dict[str, Any]:
        """Claim one real retention pass, with a hard 24-hour persisted cadence."""

        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            settings = self._conn.execute(
                "SELECT retention_policy FROM data_governance_settings WHERE id = 1"
            ).fetchone()
            retention_policy = str(settings["retention_policy"] if settings is not None else DEFAULT_RETENTION_POLICY)
            if retention_policy not in RETENTION_POLICY_DAYS:
                return {
                    "claimed": False,
                    "reason": "automatic_retention_disabled",
                    "retention_policy": retention_policy,
                }
            latest = self._conn.execute(
                "SELECT * FROM retention_runs ORDER BY created_at_ms DESC, id DESC LIMIT 1"
            ).fetchone()
            if latest is not None:
                elapsed_ms = now_ms - int(latest["created_at_ms"])
                if elapsed_ms < MIN_RETENTION_RUN_INTERVAL_MS:
                    return {
                        "claimed": False,
                        "reason": (
                            "already_running" if latest["status"] == "running" else "minimum_interval_not_elapsed"
                        ),
                        "retention_policy": retention_policy,
                        "next_run_at_ms": int(latest["created_at_ms"]) + MIN_RETENTION_RUN_INTERVAL_MS,
                        "last_run": self._retention_run_dict(latest),
                    }
                if latest["status"] == "running":
                    self._conn.execute(
                        "UPDATE retention_runs SET status = 'failed', error_count = MAX(error_count, 1), "
                        "completed_at_ms = ?, updated_at_ms = ? WHERE id = ? AND status = 'running'",
                        (now_ms, now_ms, latest["id"]),
                    )
                    self._append_governance_audit_locked(
                        event_type="retention_run.expired",
                        requested_by="retention",
                        retention_policy=str(latest["retention_policy"]),
                        occurred_at_ms=now_ms,
                        idempotency_key=f"retention_run.expired:{latest['id']}",
                        payload={"run_id": str(latest["id"])},
                    )
            cutoff_at_ms = now_ms - RETENTION_POLICY_DAYS[retention_policy] * 24 * 60 * 60 * 1_000
            run_id = _stable_id(
                "retention_run",
                retention_policy,
                str(now_ms // MIN_RETENTION_RUN_INTERVAL_MS),
            )
            self._conn.execute(
                "INSERT INTO retention_runs ("
                "id, retention_policy, status, cutoff_at_ms, candidate_count, "
                "deletion_job_count, error_count, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, 'running', ?, 0, 0, 0, ?, ?)",
                (run_id, retention_policy, cutoff_at_ms, now_ms, now_ms),
            )
            self._append_governance_audit_locked(
                event_type="retention_run.started",
                requested_by="retention",
                retention_policy=retention_policy,
                occurred_at_ms=now_ms,
                idempotency_key=f"retention_run.started:{run_id}",
                payload={"run_id": run_id, "cutoff_at_ms": cutoff_at_ms},
            )
            row = self._conn.execute(
                "SELECT * FROM retention_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
        return {"claimed": True, "run": self._retention_run_dict(row)}

    def complete_retention_run(
        self,
        *,
        run_id: str,
        candidate_count: int,
        deletion_job_count: int,
        error_count: int,
        now_ms: int,
    ) -> dict[str, Any]:
        run_id = _required(run_id, "run_id")
        candidate_count = max(0, int(candidate_count))
        deletion_job_count = max(0, int(deletion_job_count))
        error_count = max(0, int(error_count))
        now_ms = max(0, int(now_ms))
        status = "failed" if error_count else "completed"
        with self._write_transaction():
            existing = self._conn.execute(
                "SELECT * FROM retention_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"retention run not found: {run_id}")
            if existing["status"] in {"completed", "failed"}:
                return self._retention_run_dict(existing)
            self._conn.execute(
                "UPDATE retention_runs SET status = ?, candidate_count = ?, "
                "deletion_job_count = ?, error_count = ?, completed_at_ms = ?, "
                "updated_at_ms = ? WHERE id = ? AND status = 'running'",
                (
                    status,
                    candidate_count,
                    deletion_job_count,
                    error_count,
                    now_ms,
                    now_ms,
                    run_id,
                ),
            )
            row = self._conn.execute(
                "SELECT * FROM retention_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            self._append_governance_audit_locked(
                event_type=f"retention_run.{status}",
                requested_by="retention",
                retention_policy=str(row["retention_policy"]),
                occurred_at_ms=now_ms,
                idempotency_key=f"retention_run.{status}:{run_id}",
                payload={
                    "run_id": run_id,
                    "candidate_count": candidate_count,
                    "deletion_job_count": deletion_job_count,
                    "error_count": error_count,
                },
            )
        return self._retention_run_dict(row)

    def _canonical_transcript_state_locked(self, meeting_id: str) -> dict[str, Any]:
        rows = self._conn.execute(
            "SELECT segment_id, transcript_seq, revision, normalized_text, started_at_ms, recovery_job_id FROM transcript_segments "
            "WHERE meeting_id = ? AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq",
            (meeting_id,),
        ).fetchall()
        material = [
            {
                "segment_id": row["segment_id"],
                "transcript_seq": int(row["transcript_seq"]),
                "revision": int(row["revision"]),
                "text": row["normalized_text"],
            }
            for row in order_transcript_for_reading([dict(row) for row in rows])
        ]
        return {
            "revision": sum(item["revision"] for item in material),
            "hash": hashlib.sha256(_json_dump(material).encode("utf-8")).hexdigest(),
            "latest": rows[-1] if rows else None,
        }

    def capture_review_source(self, meeting_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._canonical_transcript_state_locked(_required(meeting_id, "meeting_id"))
            return {"revision": state["revision"], "hash": state["hash"]}

    def canonical_review_segment_ids(self, meeting_id: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT segment_id FROM transcript_segments WHERE meeting_id=? AND duplicate_of_segment_id IS NULL",
                (_required(meeting_id, "meeting_id"),),
            )
            return {row["segment_id"] for row in rows}

    def _invalidate_review_sources_locked(self, *, meeting_id: str, now_ms: int, source_id: str) -> None:
        rows = self._conn.execute(
            "SELECT document_id, document_kind, revision FROM review_documents "
            "WHERE meeting_id = ? AND dirty_state = 'saved'", (meeting_id,),
        ).fetchall()
        self._conn.execute(
            "UPDATE review_documents SET dirty_state = 'stale', revision = revision + 1, updated_at_ms = ? "
            "WHERE meeting_id = ? AND dirty_state = 'saved'", (now_ms, meeting_id),
        )
        # An old search projection must stop answering queries immediately.
        # Rebuilding is local work requested through the existing index job.
        self._conn.execute("DELETE FROM search_documents WHERE meeting_id = ?", (meeting_id,))
        for row in rows:
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "review_document", row["document_id"], now_ms)
            self._append_event_locked(
                meeting_id=meeting_id, event_type="review_document.source.changed",
                aggregate_type="review_document", aggregate_id=row["document_id"],
                occurred_at_ms=now_ms,
                idempotency_key=f"review_document.source:{row['document_id']}:{source_id}",
                payload={"document_kind": row["document_kind"], "revision": int(row["revision"]) + 1, "dirty_state": "stale"},
                correlation_id=meeting_id, causation_id=source_id,
            )

    def _review_document_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        with self._lock:
            origins = self._conn.execute(
                "SELECT version_kind, source_transcript_revision FROM review_document_revisions "
                "WHERE document_id = ? AND ((version_kind = 'ai_generated' AND version = ?) "
                "OR (version_kind = 'user_final' AND version = ?))",
                (row["document_id"], row["ai_version"], row["user_version"]),
            ).fetchall()
        source_revisions = {item["version_kind"]: int(item["source_transcript_revision"]) for item in origins}
        return {
            "document_id": row["document_id"],
            "meeting_id": row["meeting_id"],
            "document_kind": row["document_kind"],
            "source_transcript_revision": int(row["source_transcript_revision"]),
            "revision": int(row["revision"]),
            "ai_generated": {
                "version": int(row["ai_version"]),
                "source_transcript_revision": source_revisions.get("ai_generated", int(row["source_transcript_revision"])),
                "content": json.loads(row["ai_content_json"]) if row["ai_content_json"] is not None else None,
            },
            "user_final": {
                "version": int(row["user_version"]),
                "source_transcript_revision": source_revisions.get("user_final", int(row["source_transcript_revision"])),
                "content": json.loads(row["user_content_json"]) if row["user_content_json"] is not None else None,
                "modified": bool(row["user_modified"]),
            },
            "dirty_state": row["dirty_state"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def get_review_document(self, meeting_id: str, document_kind: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        document_kind = _validated_document_kind(document_kind)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM review_documents WHERE meeting_id = ? AND document_kind = ?",
                (meeting_id, document_kind),
            ).fetchone()
        if row is None:
            if not self.meeting_exists(meeting_id):
                raise KeyError(f"meeting not found: {meeting_id}")
            raise KeyError(f"review document not found: {meeting_id}/{document_kind}")
        return self._review_document_dict(row)

    def list_review_documents(self, meeting_id: str) -> dict[str, dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT * FROM review_documents WHERE meeting_id = ? "
                "AND document_kind IN ('minutes', 'decisions', 'action_items', 'risks', 'transcript') "
                "ORDER BY document_kind",
                (meeting_id,),
            ).fetchall()
        return {str(row["document_kind"]): self._review_document_dict(row) for row in rows}

    def list_review_document_revisions(
        self,
        meeting_id: str,
        document_kind: str,
        *,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        document = self.get_review_document(meeting_id, document_kind)
        limit = int(limit)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM review_document_revisions WHERE document_id = ? ORDER BY revision DESC LIMIT ?",
                (document["document_id"], limit),
            ).fetchall()
        return [
            {
                "document_id": row["document_id"],
                "revision": int(row["revision"]),
                "version_kind": row["version_kind"],
                "version": int(row["version"]),
                "author": row["author"],
                "source_transcript_revision": int(row["source_transcript_revision"]),
                "content": json.loads(row["content_json"]),
                "created_at_ms": int(row["created_at_ms"]),
            }
            for row in rows
        ]

    def save_user_final_document(
        self,
        *,
        meeting_id: str,
        document_kind: str,
        expected_revision: int,
        content: Any,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        document_kind = _validated_document_kind(document_kind)
        expected_revision = int(expected_revision)
        if expected_revision < 0:
            raise ValueError("expected_revision must be non-negative")
        content_json = _review_content_json(content)
        now_ms = max(0, int(now_ms))
        document_id = _stable_id("review_document", meeting_id, document_kind)
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            row = self._conn.execute(
                "SELECT * FROM review_documents WHERE meeting_id = ? AND document_kind = ?",
                (meeting_id, document_kind),
            ).fetchone()
            current_revision = int(row["revision"]) if row is not None else 0
            if expected_revision != current_revision:
                raise ReviewDocumentConflict(
                    expected_revision=expected_revision,
                    current_document=self._review_document_dict(row) if row is not None else None,
                )
            source_revision = int(self._canonical_transcript_state_locked(meeting_id)["revision"])
            revision = current_revision + 1
            user_version = int(row["user_version"]) + 1 if row is not None else 1
            created_at_ms = int(row["created_at_ms"]) if row is not None else now_ms
            self._conn.execute(
                "INSERT INTO review_documents (document_id, meeting_id, document_kind, "
                "source_transcript_revision, revision, ai_version, user_version, ai_content_json, "
                "user_content_json, user_modified, dirty_state, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, ?, ?, 0, ?, NULL, ?, 1, 'saved', ?, ?) "
                "ON CONFLICT(meeting_id, document_kind) DO UPDATE SET "
                "source_transcript_revision = excluded.source_transcript_revision, "
                "revision = excluded.revision, user_version = excluded.user_version, "
                "user_content_json = excluded.user_content_json, user_modified = 1, "
                "dirty_state = 'saved', updated_at_ms = excluded.updated_at_ms",
                (
                    document_id,
                    meeting_id,
                    document_kind,
                    source_revision,
                    revision,
                    user_version,
                    content_json,
                    created_at_ms,
                    now_ms,
                ),
            )
            self._conn.execute(
                "INSERT INTO review_document_revisions (document_id, revision, version_kind, version, "
                "author, source_transcript_revision, content_json, created_at_ms) "
                "VALUES (?, ?, 'user_final', ?, 'user', ?, ?, ?)",
                (document_id, revision, user_version, source_revision, content_json, now_ms),
            )
            stored = self._conn.execute(
                "SELECT * FROM review_documents WHERE document_id = ?", (document_id,)
            ).fetchone()
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="review_document.user_final.saved",
                aggregate_type="review_document",
                aggregate_id=document_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"review_document.user_final:{document_id}:{revision}",
                payload={"document_kind": document_kind, "revision": revision, "user_version": user_version},
                correlation_id=meeting_id,
            )
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "review_document", document_id, now_ms)
        return self._review_document_dict(stored)

    def _save_ai_generated_document_locked(
        self,
        *,
        meeting_id: str,
        document_kind: str,
        content: Any,
        author: str,
        now_ms: int,
    ) -> dict[str, Any]:
        content_json = _review_content_json(content)
        document_id = _stable_id("review_document", meeting_id, document_kind)
        row = self._conn.execute(
            "SELECT * FROM review_documents WHERE meeting_id = ? AND document_kind = ?",
            (meeting_id, document_kind),
        ).fetchone()
        if row is not None:
            replay = self._conn.execute(
                "SELECT 1 FROM review_document_revisions WHERE document_id = ? "
                "AND version_kind = 'ai_generated' AND author = ?",
                (document_id, author),
            ).fetchone()
            if replay is not None:
                return self._review_document_dict(row)
        source_revision = int(self._canonical_transcript_state_locked(meeting_id)["revision"])
        created_at_ms = int(row["created_at_ms"]) if row is not None else now_ms
        current_revision = int(row["revision"]) if row is not None else 0
        ai_version = int(row["ai_version"]) + 1 if row is not None else 1
        initialize_user = row is None or row["user_content_json"] is None
        user_version = (int(row["user_version"]) if row is not None else 0) + int(initialize_user)
        ai_revision = current_revision + 1
        final_revision = ai_revision + int(initialize_user)
        self._conn.execute(
            "INSERT INTO review_documents (document_id, meeting_id, document_kind, "
            "source_transcript_revision, revision, ai_version, user_version, ai_content_json, "
            "user_content_json, user_modified, dirty_state, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'saved', ?, ?) "
            "ON CONFLICT(meeting_id, document_kind) DO UPDATE SET "
            "source_transcript_revision = CASE WHEN review_documents.user_modified = 1 "
            "THEN review_documents.source_transcript_revision ELSE excluded.source_transcript_revision END, "
            "revision = excluded.revision, ai_version = excluded.ai_version, "
            "user_version = excluded.user_version, ai_content_json = excluded.ai_content_json, "
            "user_content_json = COALESCE(review_documents.user_content_json, excluded.user_content_json), "
            "dirty_state = CASE WHEN review_documents.user_modified = 1 THEN review_documents.dirty_state ELSE 'saved' END, "
            "updated_at_ms = excluded.updated_at_ms",
            (
                document_id,
                meeting_id,
                document_kind,
                source_revision,
                final_revision,
                ai_version,
                user_version,
                content_json,
                content_json if initialize_user else row["user_content_json"],
                created_at_ms,
                now_ms,
            ),
        )
        self._conn.execute(
            "INSERT INTO review_document_revisions (document_id, revision, version_kind, version, "
            "author, source_transcript_revision, content_json, created_at_ms) "
            "VALUES (?, ?, 'ai_generated', ?, ?, ?, ?, ?)",
            (document_id, ai_revision, ai_version, author, source_revision, content_json, now_ms),
        )
        if initialize_user:
            self._conn.execute(
                "INSERT INTO review_document_revisions (document_id, revision, version_kind, version, "
                "author, source_transcript_revision, content_json, created_at_ms) "
                "VALUES (?, ?, 'user_final', ?, 'system:initial_ai_copy', ?, ?, ?)",
                (document_id, final_revision, user_version, source_revision, content_json, now_ms),
            )
        stored = self._conn.execute("SELECT * FROM review_documents WHERE document_id = ?", (document_id,)).fetchone()
        return self._review_document_dict(stored)

    def save_ai_generated_document(
        self,
        *,
        meeting_id: str,
        document_kind: str,
        content: Any,
        author: str,
        now_ms: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        document_kind = _validated_document_kind(document_kind)
        author = _required(author, "author")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            return self._save_ai_generated_document_locked(
                meeting_id=meeting_id,
                document_kind=document_kind,
                content=content,
                author=author,
                now_ms=now_ms,
            )

    def enqueue_review_job(
        self,
        *,
        meeting_id: str,
        kind: str,
        now_ms: int,
        max_attempts: int = 3,
        observed_job_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        kind = _required(kind, "kind").lower()
        if kind not in REVIEW_JOB_KINDS:
            raise ValueError(f"kind must be one of {sorted(REVIEW_JOB_KINDS)}")
        now_ms = max(0, int(now_ms))
        max_attempts = int(max_attempts)
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            transcript = self._canonical_transcript_state_locked(meeting_id)
            latest = transcript["latest"]
            if latest is None:
                raise ValueError("review job requires at least one transcript segment")
            current = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id=? AND kind=? ORDER BY created_at_ms DESC, rowid DESC LIMIT 1",
                (meeting_id, kind),
            ).fetchone()
            if current is not None and observed_job_id is not None and observed_job_id != current["id"]:
                return {"created": False, "job": self._job_dict(current)}
            # Pending legacy end jobs used the final segment hash. Like new jobs they
            # capture the current whole transcript when their handler starts.
            if current is not None and current["status"] in {"pending", "retry_wait"}:
                return {"created": False, "job": self._job_dict(current)}
            if current is not None and current["status"] == "running" and current["generation_id"] is None:
                changed_since_claim = self._conn.execute(
                    "SELECT 1 FROM transcript_segments WHERE meeting_id=? AND updated_at_ms>? LIMIT 1",
                    (meeting_id, current["job_started_at_ms"] or current["created_at_ms"]),
                ).fetchone()
                if changed_since_claim is None:
                    return {"created": False, "job": self._job_dict(current)}
            active = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = ? AND input_version = ? "
                "AND evidence_hash = ? AND status IN ('pending', 'running', 'retry_wait') "
                "ORDER BY created_at_ms DESC, id DESC LIMIT 1",
                (meeting_id, kind, transcript["revision"], transcript["hash"]),
            ).fetchone()
            if active is not None:
                return {"created": False, "job": self._job_dict(active)}
            generation = int(
                self._conn.execute(
                    "SELECT COUNT(*) + 1 FROM jobs WHERE meeting_id = ? AND kind = ?",
                    (meeting_id, kind),
                ).fetchone()[0]
            )
            job_id = _stable_id("job", meeting_id, kind, "manual", str(generation))
            self._conn.execute(
                "INSERT INTO jobs (id, meeting_id, kind, status, priority, input_transcript_seq, "
                "input_version, evidence_segment_id, evidence_hash, generation_id, idempotency_key, "
                "attempts, max_attempts, next_attempt_at_ms, deadline_at_ms, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    kind,
                    {"minutes": 60, "approach": 50, "index": 40}[kind],
                    int(latest["transcript_seq"]),
                    int(transcript["revision"]),
                    str(latest["segment_id"]),
                    str(transcript["hash"]),
                    f"review:{kind}:{generation}",
                    f"review.retry:{meeting_id}:{kind}:{generation}",
                    max_attempts,
                    now_ms,
                    now_ms + REVIEW_JOB_DEADLINE_MS,
                    now_ms,
                    now_ms,
                ),
            )
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.review_job.retry_requested",
                aggregate_type="job",
                aggregate_id=job_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.review_job.retry_requested:{job_id}",
                payload={"job_id": job_id, "kind": kind, "input_version": transcript["revision"]},
                correlation_id=meeting_id,
            )
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return {"created": True, "job": self._job_dict(row)}

    def enqueue_transcript_correction_retry(
        self,
        *,
        meeting_id: str,
        now_ms: int,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        """Queue a bounded retry for every transcript segment without a usable correction.

        Realtime correction jobs are created per final segment, but the normal
        live path can exhaust its Provider/billing gates before any request is
        made.  A post-meeting retry must therefore reset only failed/pending
        segments and create fresh durable rows; historical failed rows remain
        intact for audit and are never mutated into a false success.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        max_attempts = int(max_attempts)
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if meeting is None:
                raise KeyError(f"meeting not found: {meeting_id}")

            active = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
                "AND status IN ('pending', 'running', 'retry_wait') "
                "ORDER BY created_at_ms DESC, id DESC LIMIT 1",
                (meeting_id,),
            ).fetchone()
            if active is not None:
                return {
                    "created": False,
                    "reason": "in_flight",
                    "jobs": [self._job_dict(active)],
                    "segment_count": 0,
                }

            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL "
                "AND correction_status IN ('failed_preserved_original', 'pending', 'processing') "
                "ORDER BY transcript_seq",
                (meeting_id,),
            ).fetchall()
            if not rows:
                return {
                    "created": False,
                    "reason": "no_retryable_segments",
                    "jobs": [],
                    "segment_count": 0,
                }

            generation = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE meeting_id = ? AND kind = 'correction'",
                    (meeting_id,),
                ).fetchone()[0]
            ) + 1
            jobs: list[dict[str, Any]] = []
            for offset, row in enumerate(rows):
                segment_id = str(row["segment_id"])
                self._conn.execute(
                    "UPDATE transcript_segments SET correction_status = 'pending', "
                    "correction_error_class = NULL, correction_updated_at_ms = ?, updated_at_ms = ? "
                    "WHERE meeting_id = ? AND segment_id = ? AND revision = 1",
                    (now_ms, now_ms, meeting_id, segment_id),
                )
                job_id = _stable_id(
                    "job", meeting_id, "correction", "manual_retry", str(generation), str(offset)
                )
                idempotency_key = f"correction.retry:{meeting_id}:{generation}:{offset}"
                self._conn.execute(
                    "INSERT INTO jobs ("
                    "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
                    "evidence_segment_id, evidence_hash, generation_id, idempotency_key, attempts, "
                    "max_attempts, next_attempt_at_ms, deadline_at_ms, created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, 'correction', 'pending', 120, ?, ?, ?, ?, ?, ?, 0, ?, ?, NULL, ?, ?)",
                    (
                        job_id,
                        meeting_id,
                        int(row["transcript_seq"]),
                        int(row["revision"]),
                        segment_id,
                        str(row["evidence_hash"]),
                        f"correction:{meeting_id}:manual_retry:{generation}:{offset}",
                        idempotency_key,
                        max_attempts,
                        now_ms,
                        now_ms,
                        now_ms,
                    ),
                )
                job = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                jobs.append(self._job_dict(job))

            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.transcript_correction.retry_requested",
                aggregate_type="transcript_correction",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.transcript_correction.retry_requested:{meeting_id}:{generation}",
                payload={
                    "meeting_id": meeting_id,
                    "generation": generation,
                    "segment_count": len(jobs),
                },
                correlation_id=meeting_id,
            )
        return {
            "created": True,
            "reason": "queued",
            "jobs": jobs,
            "segment_count": len(jobs),
        }

    def _review_publication_time_locked(
        self,
        *,
        meeting_id: str,
        job_id: str,
        kind: str,
        claim: Mapping[str, Any] | None,
        now_ms: int,
        expected_transcript_hash: str | None,
        expected_transcript_revision: int | None,
    ) -> int:
        # Direct historical/manual persistence remains compatible. Durable
        # handlers must pass the exact claim returned by claim_next_job.
        if claim is None:
            return now_ms
        clock = self._projection_clock_ms or (lambda: time.time_ns() // 1_000_000)
        now_ms = max(now_ms, int(clock()))
        self._raise_if_tombstoned_locked(meeting_id)
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if (
            row is None or claim.get("id") != job_id
            or claim.get("meeting_id") != meeting_id or row["meeting_id"] != meeting_id
            or claim.get("kind") != kind or row["kind"] != kind
            or claim.get("status") != "running" or row["status"] != "running"
            or not claim.get("lease_owner") or row["lease_owner"] != claim.get("lease_owner")
            or type(claim.get("attempts")) is not int or row["attempts"] != claim["attempts"]
            or type(claim.get("lease_until_ms")) is not int
            or int(row["lease_until_ms"] or 0) < claim["lease_until_ms"]
            or int(row["lease_until_ms"] or 0) <= now_ms
            or claim.get("deadline_at_ms") != row["deadline_at_ms"]
        ):
            raise JobLeaseLostError("post-meeting publication lost its durable claim")
        if row["deadline_at_ms"] is not None and now_ms >= int(row["deadline_at_ms"]):
            raise IntelligenceDeadlineExceeded("post-meeting publication exceeded its deadline")
        source = self._canonical_transcript_state_locked(meeting_id)
        if (
            expected_transcript_hash is None or source["hash"] != expected_transcript_hash
            or (expected_transcript_revision is not None and source["revision"] != expected_transcript_revision)
        ):
            raise ReviewSourceChangedError("review source changed during generation")
        return now_ms

    def _save_legacy_review_fields_locked(
        self, meeting_id: str, *, minutes: Mapping[str, Any] | None = None,
        approach_cards: Sequence[Mapping[str, Any]] | None = None,
    ) -> None:
        # Both repositories use this database. Updating the latest row here
        # keeps the legacy projection in the same guarded publication transaction.
        row = self._conn.execute(
            "SELECT record_json FROM asr_live_sessions WHERE session_id = ?", (meeting_id,),
        ).fetchone()
        if row is None:
            raise ReviewSourceChangedError("review source record is no longer available")
        record = json.loads(row["record_json"])
        if minutes is not None:
            record["minutes"] = dict(minutes)
        if approach_cards:
            merged = {str(card.get("card_id")): dict(card) for card in record.get("approach_cards") or []}
            merged.update({str(card.get("card_id")): dict(card) for card in approach_cards})
            record["approach_cards"] = list(merged.values())
        stored_minutes = record.get("minutes") or {}
        self._conn.execute(
            "UPDATE asr_live_sessions SET record_json = ?, has_minutes = ? WHERE session_id = ?",
            (_json_dump(record), int(bool(stored_minutes.get("minutes_md") or stored_minutes.get("minutes_json"))), meeting_id),
        )

    def save_minutes(
        self,
        *,
        meeting_id: str,
        job_id: str,
        markdown: str,
        structured: Mapping[str, Any] | None,
        degraded: bool,
        now_ms: int,
        expected_transcript_hash: str | None = None,
        expected_transcript_revision: int | None = None,
        expected_claim: Mapping[str, Any] | None = None,
        legacy_minutes: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        markdown = _required(markdown, "markdown")
        now_ms = max(0, int(now_ms))
        structured_payload = dict(structured) if structured is not None else {}
        with self._write_transaction():
            now_ms = self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="minutes", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
            if expected_transcript_hash is not None and self._canonical_transcript_state_locked(meeting_id)["hash"] != expected_transcript_hash:
                raise ReviewSourceChangedError("review source changed during generation")
            existing = self._conn.execute(
                "SELECT version, created_at_ms FROM minutes WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            version = int(existing["version"]) + 1 if existing is not None else 1
            created_at_ms = int(existing["created_at_ms"]) if existing is not None else now_ms
            self._conn.execute(
                "INSERT INTO minutes (meeting_id, job_id, version, status, markdown, "
                "structured_json, created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(meeting_id) DO UPDATE SET job_id = excluded.job_id, "
                "version = excluded.version, status = excluded.status, markdown = excluded.markdown, "
                "structured_json = excluded.structured_json, updated_at_ms = excluded.updated_at_ms",
                (
                    meeting_id,
                    job_id,
                    version,
                    "degraded" if degraded else "ready",
                    markdown,
                    _json_dump(structured) if structured is not None else None,
                    created_at_ms,
                    now_ms,
                ),
            )
            self._save_ai_generated_document_locked(
                meeting_id=meeting_id,
                document_kind="minutes",
                content={
                    "markdown": markdown,
                    "structured": dict(structured) if structured is not None else None,
                    "status": "degraded" if degraded else "ready",
                },
                author=f"ai:{job_id}",
                now_ms=now_ms,
            )
            self._save_ai_generated_document_locked(
                meeting_id=meeting_id,
                document_kind="decisions",
                content={
                    "decisions": [
                        {
                            "id": f"decision-ai-{index}",
                            "text": str(value).strip(),
                            "status": "confirmed",
                            "evidence_segment_id": None,
                        }
                        for index, value in enumerate(structured_payload.get("decisions") or [])
                        if str(value).strip()
                    ],
                },
                author=f"ai:{job_id}:decisions",
                now_ms=now_ms,
            )
            self._save_ai_generated_document_locked(
                meeting_id=meeting_id,
                document_kind="action_items",
                content={
                    "action_items": [
                        {
                            "id": f"action-ai-{index}",
                            "text": str(item.get("item") or item.get("text") or "").strip(),
                            "status": "open",
                            "evidence_segment_id": None,
                            "owner": item.get("owner"),
                            "deadline": item.get("deadline"),
                        }
                        for index, item in enumerate(structured_payload.get("action_items") or [])
                        if isinstance(item, Mapping) and str(item.get("item") or item.get("text") or "").strip()
                    ],
                },
                author=f"ai:{job_id}:action_items",
                now_ms=now_ms,
            )
            self._save_ai_generated_document_locked(
                meeting_id=meeting_id,
                document_kind="risks",
                content={
                    "risks": [
                        {
                            "id": f"risk-ai-{index}",
                            "text": str(value).strip(),
                            "status": "open",
                            "evidence_segment_id": None,
                            "mitigation": None,
                        }
                        for index, value in enumerate(structured_payload.get("risks") or [])
                        if str(value).strip()
                    ],
                },
                author=f"ai:{job_id}:risks",
                now_ms=now_ms,
            )
            artifact = self._minutes_locked(meeting_id)
            if legacy_minutes is not None:
                if expected_claim is None:
                    raise ValueError("legacy minutes publication requires a durable claim")
                self._save_legacy_review_fields_locked(meeting_id, minutes=dict(legacy_minutes))
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.minutes.ready",
                aggregate_type="minutes",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.minutes:{job_id}:{version}",
                payload=artifact,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
            self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="minutes", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
        return artifact

    def save_approach_cards(
        self,
        *,
        meeting_id: str,
        job_id: str,
        cards: list[Mapping[str, Any]],
        degraded: bool,
        now_ms: int,
        expected_transcript_hash: str | None = None,
        expected_transcript_revision: int | None = None,
        expected_claim: Mapping[str, Any] | None = None,
        legacy_cards: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            now_ms = self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="approach", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
            if expected_transcript_hash is not None and self._canonical_transcript_state_locked(meeting_id)["hash"] != expected_transcript_hash:
                raise ReviewSourceChangedError("review source changed during generation")
            existing = self._conn.execute(
                "SELECT created_at_ms FROM approach_artifacts WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            created_at_ms = int(existing["created_at_ms"]) if existing is not None else now_ms
            self._conn.execute(
                "INSERT INTO approach_artifacts (meeting_id, job_id, cards_json, degraded, "
                "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(meeting_id) DO UPDATE SET job_id = excluded.job_id, "
                "cards_json = excluded.cards_json, degraded = excluded.degraded, "
                "updated_at_ms = excluded.updated_at_ms",
                (
                    meeting_id,
                    job_id,
                    _json_dump([dict(card) for card in cards]),
                    int(bool(degraded)),
                    created_at_ms,
                    now_ms,
                ),
            )
            artifact = {
                "meeting_id": meeting_id,
                "job_id": job_id,
                "cards": [dict(card) for card in cards],
                "degraded": bool(degraded),
                "updated_at_ms": now_ms,
            }
            if legacy_cards is not None:
                if expected_claim is None:
                    raise ValueError("legacy approach publication requires a durable claim")
                self._save_legacy_review_fields_locked(meeting_id, approach_cards=legacy_cards)
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.approach.ready",
                aggregate_type="approach",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.approach:{job_id}",
                payload=artifact,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
            self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="approach", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
        return artifact

    def rebuild_search_document(
        self,
        *,
        meeting_id: str,
        job_id: str,
        now_ms: int,
        expected_claim: Mapping[str, Any] | None = None,
        expected_transcript_hash: str | None = None,
        expected_transcript_revision: int | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            now_ms = self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="index", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq",
                (meeting_id,),
            ).fetchall()
            transcript_text = "\n".join(str(row["normalized_text"]) for row in rows)
            transcript_hash = hashlib.sha256(transcript_text.encode("utf-8")).hexdigest()
            self._conn.execute(
                "INSERT INTO search_documents (meeting_id, transcript_text, transcript_hash, updated_at_ms) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(meeting_id) DO UPDATE SET "
                "transcript_text = excluded.transcript_text, transcript_hash = excluded.transcript_hash, "
                "updated_at_ms = excluded.updated_at_ms",
                (meeting_id, transcript_text, transcript_hash, now_ms),
            )
            self._save_ai_generated_document_locked(
                meeting_id=meeting_id,
                document_kind="transcript",
                content={
                    "segments": [
                        {
                            "segment_id": row["segment_id"],
                            "text": row["normalized_text"],
                            "started_at_ms": row["started_at_ms"],
                            "ended_at_ms": row["ended_at_ms"],
                        }
                        for row in rows
                    ],
                },
                author=f"ai:{job_id}",
                now_ms=now_ms,
            )
            artifact = {
                "meeting_id": meeting_id,
                "job_id": job_id,
                "transcript_hash": transcript_hash,
                "character_count": len(transcript_text),
                "updated_at_ms": now_ms,
            }
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type="meeting.index.ready",
                aggregate_type="search_document",
                aggregate_id=meeting_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"meeting.index:{job_id}:{transcript_hash}",
                payload=artifact,
                correlation_id=meeting_id,
                causation_id=job_id,
            )
            self._review_publication_time_locked(
                meeting_id=meeting_id, job_id=job_id, kind="index", claim=expected_claim,
                now_ms=now_ms, expected_transcript_hash=expected_transcript_hash,
                expected_transcript_revision=expected_transcript_revision,
            )
        return artifact

    def _minutes_locked(self, meeting_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT * FROM minutes WHERE meeting_id = ?",
            (meeting_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "meeting_id": row["meeting_id"],
            "job_id": row["job_id"],
            "version": int(row["version"]),
            "status": row["status"],
            "markdown": row["markdown"],
            "structured": json.loads(row["structured_json"]) if row["structured_json"] is not None else None,
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def commit_suggestion(
        self,
        *,
        suggestion_id: str,
        generation_id: str,
        expected_evidence_hash: str,
        final_draft_seq: int,
        text: str,
        now_ms: int,
        runtime: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        ttft_ms: int | None = None,
        completed_ms: int | None = None,
        expected_job_id: str | None = None,
        expected_lease_owner: str | None = None,
    ) -> dict[str, Any] | None:
        suggestion_id = _required(suggestion_id, "suggestion_id")
        generation_id = _required(generation_id, "generation_id")
        expected_evidence_hash = _required(expected_evidence_hash, "expected_evidence_hash")
        text = _required(text, "text")
        final_draft_seq = int(final_draft_seq)
        now_ms = max(0, int(now_ms))
        normalized_job_id = str(expected_job_id or "").strip() or None
        normalized_lease_owner = str(expected_lease_owner or "").strip() or None
        normalized_runtime = " ".join(str(runtime or "").split()) or None
        normalized_provider = " ".join(str(provider or "").split()) or None
        normalized_model = " ".join(str(model or "").split()) or None
        normalized_ttft_ms = max(0, int(ttft_ms)) if ttft_ms is not None else None
        normalized_completed_ms = max(0, int(completed_ms)) if completed_ms is not None else None
        if (normalized_job_id is None) != (normalized_lease_owner is None):
            raise ValueError("expected_job_id and expected_lease_owner must be provided together")
        with self._write_transaction():
            if normalized_job_id is not None:
                self._assert_job_lease_locked(
                    job_id=normalized_job_id,
                    lease_owner=normalized_lease_owner,
                    now_ms=now_ms,
                )
            context_row = self._conn.execute(
                "SELECT meeting_id, context_evidence_json,source_evidence_json,input_context_json FROM suggestions WHERE suggestion_id = ?",
                (suggestion_id,),
            ).fetchone()
            if context_row is not None:
                document_bindings = json.loads(context_row["source_evidence_json"] or "[]")
                if document_bindings and source_evidence_state(self._conn, context_row["meeting_id"], document_bindings) != "valid":
                    return None
                input_binding = json.loads(context_row["input_context_json"] or "{}")
                if input_binding:
                    from .user_memory import input_context_state

                    if input_context_state(self._conn, context_row["meeting_id"], input_binding) != "valid":
                        return None
                for binding in json.loads(context_row["context_evidence_json"] or "[]"):
                    source = self._conn.execute(
                        "SELECT evidence_hash FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                        (context_row["meeting_id"], binding["segment_id"]),
                    ).fetchone()
                    if source is None or source["evidence_hash"] != binding["evidence_hash"]:
                        return None
            result = self._conn.execute(
                "UPDATE suggestions SET status = 'committed', text = ?, final_draft_seq = ?, "
                "runtime = COALESCE(?, runtime), provider = COALESCE(?, provider), "
                "model = COALESCE(?, model), ttft_ms = COALESCE(?, ttft_ms), "
                "completed_ms = COALESCE(?, completed_ms), error_class = NULL, "
                "committed_at_ms = ?, updated_at_ms = ? "
                "WHERE suggestion_id = ? AND generation_id = ? AND status = 'draft' "
                "AND evidence_hash = ? AND draft_seq = ? "
                "AND EXISTS ("
                "SELECT 1 FROM transcript_segments AS segment "
                "WHERE segment.meeting_id = suggestions.meeting_id "
                "AND segment.segment_id = suggestions.evidence_segment_id "
                "AND segment.transcript_seq = suggestions.evidence_transcript_seq "
                "AND segment.evidence_hash = suggestions.evidence_hash"
                ")",
                (
                    text,
                    final_draft_seq,
                    normalized_runtime,
                    normalized_provider,
                    normalized_model,
                    normalized_ttft_ms,
                    normalized_completed_ms,
                    now_ms,
                    now_ms,
                    suggestion_id,
                    generation_id,
                    expected_evidence_hash,
                    final_draft_seq,
                ),
            )
            if result.rowcount != 1:
                return None
            row = self._conn.execute("SELECT * FROM suggestions WHERE suggestion_id = ?", (suggestion_id,)).fetchone()
            suggestion = self._suggestion_dict(row)
            self._append_event_locked(
                meeting_id=str(row["meeting_id"]),
                event_type="suggestion.committed",
                aggregate_type="suggestion",
                aggregate_id=suggestion_id,
                occurred_at_ms=now_ms,
                idempotency_key=f"suggestion.committed:{suggestion_id}:{final_draft_seq}",
                payload=suggestion,
                correlation_id=generation_id,
                causation_id=str(row["job_id"] or "") or None,
            )
        return suggestion

    def get_snapshot(
        self,
        meeting_id: str,
        *,
        segment_limit: int = 500,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        segment_limit = int(segment_limit)
        if not 1 <= segment_limit <= 1_000:
            raise ValueError("segment_limit must be between 1 and 1000")
        snapshot_now_ms = time.time_ns() // 1_000_000
        with self._lock:
            last_seq = int(
                self._conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM meeting_events WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()[0]
            )
            total_segments = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM transcript_segments WHERE meeting_id = ? AND duplicate_of_segment_id IS NULL",
                    (meeting_id,),
                ).fetchone()[0]
            )
            source_duplicate_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM transcript_segments WHERE meeting_id = ? "
                    "AND duplicate_of_segment_id IS NOT NULL",
                    (meeting_id,),
                ).fetchone()[0]
            )
            segment_rows = list(
                reversed(
                    self._conn.execute(
                        "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                        "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT ?",
                        (meeting_id, segment_limit),
                    ).fetchall()
                )
            )
            paragraph_rows = self._conn.execute(
                "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? ORDER BY start_ms, paragraph_id",
                (meeting_id,),
            ).fetchall()
            paragraph_checkpoint_rows = self._conn.execute(
                "SELECT paragraph_id, checkpoint_id FROM semantic_paragraph_checkpoints "
                "WHERE meeting_id = ? ORDER BY paragraph_id, ordinal",
                (meeting_id,),
            ).fetchall()
            suggestion_rows = self._conn.execute(
                "SELECT * FROM suggestions WHERE meeting_id = ? "
                "ORDER BY evidence_transcript_seq, created_at_ms, suggestion_id",
                (meeting_id,),
            ).fetchall()
            meeting_row = self._conn.execute(
                "SELECT * FROM meetings WHERE id = ?",
                (meeting_id,),
            ).fetchone()
            state = self._meeting_state_locked(meeting_id)
            discussion_row = self._current_discussion_locked(meeting_id)
            discussion = self._agent_work_item_dict(discussion_row) if discussion_row is not None else None
            jobs = self.list_jobs(meeting_id=meeting_id)
            minutes = self._minutes_locked(meeting_id)
            approach_row = self._conn.execute(
                "SELECT * FROM approach_artifacts WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            review_document_rows = self._conn.execute(
                "SELECT * FROM review_documents WHERE meeting_id = ? "
                "AND document_kind IN ('minutes', 'decisions', 'action_items', 'risks', 'transcript') "
                "ORDER BY document_kind",
                (meeting_id,),
            ).fetchall()
            intelligence_event = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' ORDER BY seq DESC LIMIT 1",
                (meeting_id,),
            ).fetchone()
            audio_rows = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? ORDER BY track, epoch, chunk_seq",
                (meeting_id,),
            ).fetchall()
            recording_rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? ORDER BY track, epoch",
                (meeting_id,),
            ).fetchall()
            import_job_row = self._conn.execute(
                "SELECT * FROM recording_import_jobs WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            realtime_provider_reservations = {
                reservation_id: self._public_realtime_provider_reservation(
                    payload,
                    now_ms=snapshot_now_ms,
                )
                for reservation_id, payload in self._realtime_provider_reservation_states_locked(
                    meeting_id
                ).items()
            }
        meeting = self._meeting_dict(meeting_row) if meeting_row is not None else None
        follow_up: dict[str, Any] | None = None
        intelligence_timing: dict[str, Any] | None = None
        coach_decision: dict[str, Any] | None = None
        if intelligence_event is not None:
            intelligence_payload = json.loads(intelligence_event["payload_json"] or "{}")
            raw_follow_up = intelligence_payload.get("follow_up")
            if isinstance(raw_follow_up, Mapping):
                follow_up = dict(raw_follow_up)
            raw_timing = intelligence_payload.get("timing")
            if isinstance(raw_timing, Mapping):
                intelligence_timing = dict(raw_timing)
            raw_decision = intelligence_payload.get("coach_decision")
            if isinstance(raw_decision, Mapping):
                coach_decision = dict(raw_decision)

        def project_provider_reservation(value: Any) -> Any:
            if not isinstance(value, Mapping):
                return value
            embedded = value.get("provider_reservation")
            if not isinstance(embedded, Mapping):
                return dict(value)
            reservation_id = str(embedded.get("reservation_id") or "").strip()
            authoritative = realtime_provider_reservations.get(reservation_id)
            if authoritative is None:
                return dict(value)
            return {
                **dict(value),
                "provider_reservation": {
                    **dict(embedded),
                    **authoritative,
                },
            }

        coach_decision = project_provider_reservation(coach_decision)
        follow_up = project_provider_reservation(follow_up)
        paragraph_checkpoint_ids: dict[str, list[str]] = {}
        for mapping in paragraph_checkpoint_rows:
            paragraph_checkpoint_ids.setdefault(str(mapping["paragraph_id"]), []).append(str(mapping["checkpoint_id"]))
        semantic_paragraphs = [
            self._semantic_paragraph_dict(
                row,
                checkpoint_ids=paragraph_checkpoint_ids.get(str(row["paragraph_id"]), []),
            )
            for row in paragraph_rows
        ]
        review_documents = {str(row["document_kind"]): self._review_document_dict(row) for row in review_document_rows}
        snapshot_segments = [self._segment_dict(row) for row in segment_rows]
        _project_terminal_correction_status(snapshot_segments,
            meeting_state=str(meeting["state"] if meeting is not None else "unknown"),
            active_correction=any(item["kind"] == "correction" and item["status"] in {"pending", "running", "retry_wait"} for item in jobs))
        recording_dicts = [self._recording_session_dict(row) for row in recording_rows]
        capture = _capture_freshness_summary(
            recording_dicts,
            meeting_state=str(meeting["state"] if meeting is not None else "unknown"),
            now_ms=snapshot_now_ms,
        )
        recording_statuses = {str(row["status"]) for row in recording_rows}
        # A failed export from an earlier capture remains inspectable, but
        # must not hide the fresh lease of a successfully resumed recording.
        if capture["state"] == "active":
            audio_status = "recording"
        elif any(recording_attempt_failed(row) for row in recording_dicts):
            audio_status = "partial_failure" if "ready" in recording_statuses else "failed"
        elif "active" in recording_statuses:
            audio_status = "unknown"
        elif any(recording_needs_assembly(row) for row in recording_dicts):
            audio_status = "assembling"
        elif "ready" in recording_statuses or (
            audio_rows and meeting is not None and meeting["state"] != "live"
        ):
            audio_status = "saved"
        elif audio_rows:
            audio_status = "recording"
        else:
            # A live meeting is created before the capture transport starts.
            # Without an active session or durable audio chunk, report that
            # waiting state instead of claiming that recording is active.
            audio_status = "unknown"
        recording_indicator = (
            {"state": "error", "label": "部分录音未成功，已保存部分可回放"}
            if audio_status == "partial_failure"
            else
            {"state": "error", "label": "录音整理失败"}
            if audio_status == "failed"
            else {"state": "paused", "label": "录音待恢复"}
            if capture["state"] == "recoverable"
            else {"state": "active", "label": "正在录音"}
            if audio_status == "recording"
            else {"state": "busy", "label": "正在整理录音"}
            if audio_status == "assembling"
            else {"state": "idle", "label": "录音已保存"}
            if audio_status == "saved"
            else {"state": "unknown", "label": "等待录音"}
        )
        ai_busy = any(job["status"] in {"pending", "running", "retry_wait"} for job in jobs)
        review_jobs: dict[str, dict[str, Any]] = {}
        for job in jobs:
            kind = str(job["kind"])
            if kind not in {"minutes", "approach", "index"}:
                continue
            current = review_jobs.get(kind)
            if current is not None and int(current["created_at_ms"]) > int(job["created_at_ms"]):
                continue
            review_jobs[kind] = {
                "id": job["id"],
                "kind": kind,
                "status": job["status"],
                "attempts": job["attempts"],
                "max_attempts": job["max_attempts"],
                "error_class": _public_job_error_class(job["error_class"]),
                "error_message": _public_job_error_message(job["error_class"]),
                "retryable": job["status"] in {"failed", "cancelled"},
                "created_at_ms": job["created_at_ms"],
                "updated_at_ms": job["updated_at_ms"],
                "completed_at_ms": job["completed_at_ms"],
            }
            raw_output = job.get("output")
            if isinstance(raw_output, Mapping):
                safe_output = {key: raw_output[key] for key in ("degraded", "correction_degraded")
                               if type(raw_output.get(key)) is bool}
                reason = raw_output.get("correction_degraded_reason")
                if isinstance(reason, str) and reason in {
                    "correction_partial_coverage", "correction_jobs_missing", "correction_has_no_successful_job",
                    "correction_no_verified_segments",
                    "correction_wait_timeout", "correction_provider_not_configured",
                    "correction_provider_rates_not_configured", "correction_provider_budget_exhausted",
                    "v2_persistence_unavailable",
                }:
                    safe_output["correction_degraded_reason"] = reason
                if safe_output:
                    review_jobs[kind]["output"] = safe_output
        imported_recordings = [
            row for row in recording_rows if row["source_type"] == "imported_file"
        ]
        if import_job_row is not None or imported_recordings:
            # Upload/processing/retry timestamps are audit clocks, not the
            # duration of a prerecorded meeting. Do not invent a duration
            # before its normalized recording has been registered.
            ready_imports = [row for row in imported_recordings if row["status"] == "ready"]
            runtime_elapsed_ms = (
                sum(int(row["duration_ms"]) for row in ready_imports)
                if ready_imports
                else None
            )
        else:
            runtime_elapsed_ms = (
                max(
                    0,
                    int(
                        (meeting["ended_at_ms"] or meeting["updated_at_ms"])
                        - (meeting["started_at_ms"] or meeting["created_at_ms"])
                    ),
                )
                if meeting is not None
                else None
            )
        return {
            "meeting_id": meeting_id,
            "title": meeting["title"] if meeting is not None else None,
            "last_seq": last_seq,
            "segments": order_transcript_for_reading(snapshot_segments),
            "semantic_paragraphs": semantic_paragraphs,
            "active_paragraph": next(
                (paragraph for paragraph in semantic_paragraphs if paragraph["status"] == "active"),
                None,
            ),
            "transcript_page": {
                "returned": len(segment_rows),
                "total": total_segments,
                "source_duplicate_count": source_duplicate_count,
                "has_more": total_segments > len(segment_rows),
                "first_seq": int(segment_rows[0]["transcript_seq"]) if segment_rows else None,
                "last_seq": int(segment_rows[-1]["transcript_seq"]) if segment_rows else None,
            },
            "suggestions": [self._suggestion_dict(row) for row in suggestion_rows],
            "jobs": [self._job_status_summary(job) for job in jobs],
            "current_topic": state["current_topic"],
            "discussion": discussion,
            "open_questions": state["open_questions"],
            "follow_up": follow_up,
            "coach_decision": coach_decision,
            "realtime_provider_reservations": realtime_provider_reservations,
            "intelligence_timing": intelligence_timing,
            "decision_candidates": state["decision_candidates"],
            "action_items": state["action_items"],
            "risks": state["risks"],
            "active_partial": None,
            "minutes": minutes,
            "approach_cards": json.loads(approach_row["cards_json"]) if approach_row is not None else [],
            "approach_artifact": {
                "job_id": approach_row["job_id"],
                "created_at_ms": int(approach_row["created_at_ms"]),
                "updated_at_ms": int(approach_row["updated_at_ms"]),
            } if approach_row is not None else None,
            "review_jobs": review_jobs,
            "import_job": self._import_job_dict(import_job_row) if import_job_row is not None else None,
            "documents": review_documents,
            "review": {
                "status": (
                    "failed"
                    if any(job["status"] in {"failed", "cancelled"} for job in review_jobs.values())
                    else "processing"
                    if any(job["status"] in {"pending", "running", "retry_wait"} for job in review_jobs.values())
                    else "degraded"
                    if (minutes is not None and minutes["status"] == "degraded")
                    or (approach_row is not None and approach_row["degraded"])
                    else "ready"
                    if meeting is not None and meeting["state"] == "ended"
                    else "unavailable"
                ),
                "minutes_status": minutes["status"] if minutes is not None else None,
                "approach_status": ("degraded" if approach_row is not None and approach_row["degraded"] else "ready")
                if approach_row is not None
                else None,
                "indexed": any(job["kind"] == "index" and job["status"] == "succeeded" for job in review_jobs.values()),
            },
            "audio": {
                "chunk_count": len(audio_rows),
                "duration_ms": sum(int(row["duration_ms"]) for row in audio_rows),
                "file_size_bytes": sum(int(row["file_size_bytes"]) for row in audio_rows),
                "tracks": sorted({str(row["track"]) for row in audio_rows}),
                "status": audio_status,
            },
            "runtime": {
                "phase": meeting["state"] if meeting is not None else "unknown",
                "capture": capture,
                "recording": recording_indicator,
                "input": {"state": "unknown", "label": "等待输入状态"},
                "ai": {
                    "state": "busy" if ai_busy else "idle",
                    "label": "AI 正在处理" if ai_busy else "AI 已同步",
                    "error_class": None,
                },
                "elapsed_ms": runtime_elapsed_ms,
            },
        }

    def capture_acceptance_evidence(
        self,
        meeting_id: str,
        *,
        max_segments: int = 10_000,
        max_events: int = 10_000,
    ) -> dict[str, Any]:
        """Capture one revision-pinned acceptance view in a SQLite read transaction.

        The live-session and usage tables share the application database but
        are normally read through separate repository connections. Reading
        them here prevents an evidence exporter from combining different
        event, transcript, session, and usage revisions.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        max_segments = int(max_segments)
        max_events = int(max_events)
        if not 1 <= max_segments <= 100_000:
            raise ValueError("max_segments must be between 1 and 100000")
        if not 1 <= max_events <= 100_000:
            raise ValueError("max_events must be between 1 and 100000")
        captured_at_ms = time.time_ns() // 1_000_000

        with self._lock:
            if self._closed:
                raise RuntimeError("V2Persistence is closed")
            owns_transaction = not self._conn.in_transaction
            if owns_transaction:
                self._conn.execute("BEGIN")
            try:
                meeting_row = self._conn.execute(
                    "SELECT * FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                if meeting_row is None:
                    raise KeyError(f"meeting not found: {meeting_id}")
                event_high_water_mark = int(
                    self._conn.execute(
                        "SELECT COALESCE(MAX(seq), 0) FROM meeting_events WHERE meeting_id = ?",
                        (meeting_id,),
                    ).fetchone()[0]
                )
                transcript_high_water_mark = int(
                    self._conn.execute(
                        "SELECT COALESCE(MAX(transcript_seq), 0) FROM transcript_segments "
                        "WHERE meeting_id = ?",
                        (meeting_id,),
                    ).fetchone()[0]
                )
                canonical_total = int(
                    self._conn.execute(
                        "SELECT COUNT(*) FROM transcript_segments WHERE meeting_id = ? "
                        "AND duplicate_of_segment_id IS NULL",
                        (meeting_id,),
                    ).fetchone()[0]
                )
                segment_rows = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                    "AND transcript_seq <= ? ORDER BY transcript_seq LIMIT ?",
                    (meeting_id, transcript_high_water_mark, max_segments + 1),
                ).fetchall()
                event_rows = self._conn.execute(
                    "SELECT * FROM meeting_events WHERE meeting_id = ? AND seq <= ? "
                    "ORDER BY seq LIMIT ?",
                    (meeting_id, event_high_water_mark, max_events + 1),
                ).fetchall()
                live_row = self._conn.execute(
                    "SELECT record_json, last_activity_ms FROM asr_live_sessions WHERE session_id = ?",
                    (meeting_id,),
                ).fetchone()
                usage_high_water_id = int(
                    self._conn.execute(
                        "SELECT COALESCE(MAX(id), 0) FROM llm_usage_ledger WHERE session_id = ?",
                        (meeting_id,),
                    ).fetchone()[0]
                )
                usage_rows = self._conn.execute(
                    "SELECT id, session_id, purpose, provider, model, prompt_tokens, "
                    "completion_tokens, total_tokens, timestamp_ms FROM llm_usage_ledger "
                    "WHERE session_id = ? AND id <= ? ORDER BY id",
                    (meeting_id, usage_high_water_id),
                ).fetchall()
                snapshot = self.get_snapshot(
                    meeting_id,
                    segment_limit=min(max_segments, 1_000),
                )
                transcript_state = self._canonical_transcript_state_locked(meeting_id)
            except BaseException:
                if owns_transaction and self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                if owns_transaction:
                    self._conn.execute("COMMIT")

        segment_truncated = len(segment_rows) > max_segments
        event_truncated = len(event_rows) > max_events
        segments = [self._segment_dict(row) for row in segment_rows[:max_segments]]
        events = [self._event_dict(row) for row in event_rows[:max_events]]
        live_session = json.loads(live_row["record_json"]) if live_row is not None else None
        usage = [
            {
                "id": int(row["id"]),
                "session_id": row["session_id"],
                "purpose": row["purpose"],
                "provider": row["provider"],
                "model": row["model"],
                "prompt_tokens": int(row["prompt_tokens"]),
                "completion_tokens": int(row["completion_tokens"]),
                "total_tokens": int(row["total_tokens"]),
                "timestamp_ms": int(row["timestamp_ms"]),
            }
            for row in usage_rows
        ]

        consistency_errors: list[str] = []
        if int(snapshot.get("last_seq") or 0) != event_high_water_mark:
            consistency_errors.append("snapshot_event_high_water_mismatch")
        if int(meeting_row["latest_seq"] or 0) != event_high_water_mark:
            consistency_errors.append("meeting_event_high_water_mismatch")
        canonical_segments = [
            segment for segment in segments if segment.get("duplicate_of_segment_id") is None
        ]
        snapshot_transcript_total = int((snapshot.get("transcript_page") or {}).get("total") or 0)
        # ``get_snapshot`` intentionally caps its inline segment window at
        # 1,000 rows.  The atomic capture may request a larger bounded export,
        # so compare the page's authoritative total with the database view and
        # only require the captured rows to be complete when no truncation was
        # requested.
        if snapshot_transcript_total != canonical_total:
            consistency_errors.append("snapshot_transcript_count_mismatch")
        if not segment_truncated and len(canonical_segments) != canonical_total:
            consistency_errors.append("captured_transcript_count_mismatch")

        # A pinned transaction prevents torn reads, but the capture must also
        # prove that the event-sourced transcript and current segment table
        # describe the same revisions.  The latest finalized/revised event is
        # authoritative for text fields; speaker-only revisions intentionally
        # do not replace that payload.
        initial_transcript_events: dict[str, Mapping[str, Any]] = {}
        latest_transcript_events: dict[str, Mapping[str, Any]] = {}
        event_sequences: list[int] = []
        for event in events:
            try:
                event_sequences.append(int(event.get("seq") or 0))
            except (TypeError, ValueError, OverflowError):
                consistency_errors.append("event_sequence_invalid")
            event_type = str(event.get("type") or "")
            if event_type not in {
                "transcript.segment.finalized",
                "transcript.segment.revised",
                "transcript.segment.source_duplicate",
            }:
                continue
            payload = event.get("payload")
            if not isinstance(payload, Mapping):
                consistency_errors.append("transcript_event_payload_invalid")
                continue
            segment_id = str(
                payload.get("segment_id") or event.get("aggregate_id") or ""
            ).strip()
            if not segment_id:
                consistency_errors.append("transcript_event_segment_id_missing")
                continue
            if event_type in {
                "transcript.segment.finalized",
                "transcript.segment.source_duplicate",
            }:
                initial_transcript_events.setdefault(segment_id, payload)
            latest_transcript_events[segment_id] = payload
        if not event_truncated and event_sequences != list(
            range(1, event_high_water_mark + 1)
        ):
            consistency_errors.append("event_sequence_not_contiguous")

        for segment in segments:
            segment_id = str(segment.get("segment_id") or "")
            normalized_text = str(segment.get("normalized_text") or "").strip()
            if not normalized_text:
                consistency_errors.append(
                    f"segment_missing_normalized_text:{segment_id}"
                )
                continue
            expected_hash = transcript_evidence_hash(
                segment_id,
                normalized_text,
            )
            if str(segment.get("evidence_hash") or "") != expected_hash:
                consistency_errors.append(
                    f"segment_evidence_hash_mismatch:{segment_id}"
                )
            event_payload = latest_transcript_events.get(segment_id)
            if event_payload is None:
                consistency_errors.append(f"segment_event_missing:{segment_id}")
                continue
            for field in (
                "segment_id",
                "transcript_seq",
                "revision",
                "evidence_hash",
                "normalized_text",
            ):
                if event_payload.get(field) != segment.get(field):
                    consistency_errors.append(
                        f"segment_event_{field}_mismatch:{segment_id}"
                    )

        if live_session is not None:
            if str(live_session.get("session_id") or "") != meeting_id:
                consistency_errors.append("live_session_meeting_id_mismatch")
            segments_by_id = {
                str(segment.get("segment_id") or ""): segment
                for segment in segments
                if str(segment.get("segment_id") or "")
            }
            for live_event in live_session.get("events") or []:
                if not isinstance(live_event, Mapping):
                    continue
                event_type = str(live_event.get("event_type") or "")
                if event_type not in {"final", "transcript_final"}:
                    continue
                payload = live_event.get("payload")
                payload = payload if isinstance(payload, Mapping) else live_event
                if payload.get("authoritative") is False:
                    continue
                segment_id = str(payload.get("segment_id") or "").strip()
                live_text = str(
                    payload.get("normalized_text") or payload.get("text") or ""
                ).strip()
                if not segment_id or not live_text:
                    continue
                durable_segment = segments_by_id.get(segment_id)
                if durable_segment is None:
                    consistency_errors.append(
                        f"live_session_segment_missing:{segment_id}"
                    )
                    continue
                # The live final is the initial locally refined canonical
                # observation. Later correction events update the durable
                # canonical text, while raw ``text`` may predate local
                # refinement. Compare the live observation with its initial
                # finalized event; the latest revision is verified separately.
                initial_payload = initial_transcript_events.get(segment_id, {})
                initial_text = str(
                    initial_payload.get("normalized_text")
                    or initial_payload.get("text")
                    or durable_segment.get("correction_before_text")
                    or durable_segment.get("normalized_text")
                    or durable_segment.get("text")
                    or ""
                ).strip()
                if initial_text != live_text:
                    consistency_errors.append(
                        f"live_session_segment_text_mismatch:{segment_id}"
                    )
        if segment_truncated:
            consistency_errors.append("segment_export_truncated")
        if event_truncated:
            consistency_errors.append("event_export_truncated")

        job_state = list(snapshot.get("jobs") or [])
        event_sha256 = hashlib.sha256(_json_dump(events).encode("utf-8")).hexdigest()
        transcript_segments_sha256 = hashlib.sha256(
            _json_dump(segments).encode("utf-8")
        ).hexdigest()
        live_session_sha256 = (
            hashlib.sha256(_json_dump(live_session).encode("utf-8")).hexdigest()
            if live_session is not None
            else None
        )
        usage_sha256 = hashlib.sha256(_json_dump(usage).encode("utf-8")).hexdigest()
        job_state_sha256 = hashlib.sha256(
            _json_dump(job_state).encode("utf-8")
        ).hexdigest()

        capture = {
            "schema_version": "meeting_copilot.acceptance_evidence.v1",
            "captured_at_ms": captured_at_ms,
            "meeting_id": meeting_id,
            "lineage": {
                "meeting_revision": int(meeting_row["revision"]),
                "event_high_water_mark": event_high_water_mark,
                "transcript_high_water_mark": transcript_high_water_mark,
                "transcript_revision": int(transcript_state["revision"]),
                "transcript_sha256": str(transcript_state["hash"]),
                "transcript_segments_sha256": transcript_segments_sha256,
                "event_count": len(events),
                "event_sha256": event_sha256,
                "live_session_last_activity_ms": (
                    int(live_row["last_activity_ms"])
                    if live_row is not None
                    and live_row["last_activity_ms"] is not None
                    else None
                ),
                "live_session_sha256": live_session_sha256,
                "usage_high_water_id": usage_high_water_id,
                "usage_count": len(usage),
                "usage_sha256": usage_sha256,
                "job_count": len(job_state),
                "job_state_sha256": job_state_sha256,
            },
            "snapshot": snapshot,
            "transcript": {
                "segments": segments,
                "segment_count": len(segments),
            },
            "events": events,
            "live_session": live_session,
            "usage_ledger": usage,
            "consistency": {
                "acceptance_eligible": not consistency_errors,
                "errors": consistency_errors,
            },
        }
        # ``captured_at_ms`` records when the exporter observed the pinned
        # view, but it is not part of the view's identity.  Excluding that
        # volatile lineage field makes repeated exports of an unchanged
        # database revision byte-for-byte verifiable while retaining the
        # timestamp in the returned artifact for audit context.
        hash_payload = dict(capture)
        hash_payload.pop("captured_at_ms", None)
        capture["capture_sha256"] = hashlib.sha256(
            _json_dump(hash_payload).encode("utf-8")
        ).hexdigest()
        return capture

    def meeting_exists(self, meeting_id: str) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM meetings WHERE id = ?",
                    (meeting_id,),
                ).fetchone()
                is not None
            )

    def is_meeting_tombstoned(self, meeting_id: str) -> bool:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            return (
                self._conn.execute(
                    "SELECT 1 FROM meeting_tombstones WHERE meeting_id = ?",
                    (meeting_id,),
                ).fetchone()
                is not None
            )

    def list_transcript_segments(
        self,
        meeting_id: str,
        *,
        after_transcript_seq: int = 0,
        limit: int = 200,
        include_source_duplicates: bool = False,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        after_transcript_seq = max(0, int(after_transcript_seq))
        limit = int(limit)
        if not 1 <= limit <= 1_000:
            raise ValueError("limit must be between 1 and 1000")
        with self._lock:
            duplicate_filter = "" if include_source_duplicates else "AND duplicate_of_segment_id IS NULL "
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND transcript_seq > ? " + duplicate_filter + "ORDER BY transcript_seq LIMIT ?",
                (meeting_id, after_transcript_seq, limit + 1),
            ).fetchall()
            meeting = self._conn.execute("SELECT state FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
            active_correction = self._conn.execute(
                "SELECT 1 FROM jobs WHERE meeting_id=? AND kind='correction' AND status IN ('pending','running','retry_wait') LIMIT 1",
                (meeting_id,),
            ).fetchone() is not None
        has_more = len(rows) > limit
        visible = rows[:limit]
        segments = [self._segment_dict(row) for row in visible]
        _project_terminal_correction_status(segments,
            meeting_state=str(meeting["state"] if meeting is not None else "unknown"), active_correction=active_correction)
        return {
            "meeting_id": meeting_id,
            "after_transcript_seq": after_transcript_seq,
            "segments": segments,
            "include_source_duplicates": bool(include_source_duplicates),
            "has_more": has_more,
            "next_after_transcript_seq": (segments[-1]["transcript_seq"] if segments else after_transcript_seq),
        }

    def list_semantic_paragraphs(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? ORDER BY start_ms, paragraph_id",
                (meeting_id,),
            ).fetchall()
            mappings = self._conn.execute(
                "SELECT paragraph_id, checkpoint_id FROM semantic_paragraph_checkpoints "
                "WHERE meeting_id = ? ORDER BY paragraph_id, ordinal",
                (meeting_id,),
            ).fetchall()
        checkpoint_ids: dict[str, list[str]] = {}
        for mapping in mappings:
            checkpoint_ids.setdefault(str(mapping["paragraph_id"]), []).append(str(mapping["checkpoint_id"]))
        return {
            "meeting_id": meeting_id,
            "paragraphs": [
                self._semantic_paragraph_dict(
                    row,
                    checkpoint_ids=checkpoint_ids.get(str(row["paragraph_id"]), []),
                )
                for row in rows
            ],
        }

    def _validate_host_coach_evidence_locked(
        self, meeting_id: str, evidence: Any, intervention: Mapping[str, Any],
    ) -> None:
        """Called inside the projection write transaction, never as a preflight."""
        if not isinstance(evidence, list) or not 1 <= len(evidence) <= 6:
            raise IntelligenceProjectionError("invalid host evidence snapshot")
        meeting = self._conn.execute("SELECT state FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        if meeting is None or meeting["state"] != "live":
            raise IntelligenceEvidenceSuperseded("host evidence meeting is no longer live")
        cited = set(intervention.get("evidence_segment_ids") or [])
        seen: set[str] = set()
        fields = ("revision", "evidence_hash", "normalized_text", "source_track", "correction_status",
                  "transcript_seq", "started_at_ms", "ended_at_ms")
        for item in evidence:
            if not isinstance(item, Mapping):
                raise IntelligenceProjectionError("invalid host evidence item")
            segment_id = item.get("segment_id")
            if not isinstance(segment_id, str) or segment_id not in cited or segment_id in seen:
                raise IntelligenceProjectionError("host evidence must uniquely reference cited segments")
            seen.add(segment_id)
            row = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ? "
                "AND duplicate_of_segment_id IS NULL", (meeting_id, segment_id),
            ).fetchone()
            if row is None or any(field not in item or row[field] != item[field] for field in fields):
                raise IntelligenceEvidenceSuperseded("host evidence changed before projection")

    def query_live_coach_evidence(
        self, meeting_id: str, *, query: str | None = None,
        segment_ids: tuple[str, ...] = (), limit: int = 6,
        include_neighbors: bool = False,
    ) -> list[dict[str, Any]]:
        """Host-only lookup; callers bind meeting_id, never take it from a tool."""
        meeting_id = _required(meeting_id, "meeting_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 6:
            raise ValueError("evidence limit must be between 1 and 6")
        if query is not None:
            if segment_ids or not isinstance(query, str) or not 2 <= len(query.strip()) <= 160:
                raise ValueError("evidence query must contain 2 to 160 characters")
            # Literal phrase matching makes wildcard/SQL-looking input ordinary text.
            predicate = "instr(lower(normalized_text), lower(?)) > 0"
            parameters: tuple[Any, ...] = (query.strip(),)
        else:
            if not segment_ids or len(segment_ids) > 6 or any(not isinstance(i, str) or not i for i in segment_ids):
                raise ValueError("evidence lookup requires 1 to 6 segment ids")
            predicate = "segment_id IN (" + ",".join("?" for _ in segment_ids) + ")"
            parameters = tuple(segment_ids)
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,),
            ).fetchone()
            if meeting is None or meeting["state"] != "live":
                raise ValueError("coach evidence requires a live meeting")
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL AND " + predicate
                + " ORDER BY transcript_seq DESC LIMIT ?",
                (meeting_id, *parameters, limit),
            ).fetchall()
            result = [self._segment_dict(row) for row in rows]
            if include_neighbors and result:
                ids = {item["segment_id"] for item in result}
                seqs = [item["transcript_seq"] for item in result]
                lo, hi = max(0, min(seqs) - 1), max(seqs) + 1
                nearby = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                    "AND duplicate_of_segment_id IS NULL AND transcript_seq BETWEEN ? AND ? "
                    "ORDER BY transcript_seq ASC LIMIT 12", (meeting_id, lo, hi),
                ).fetchall()
                for row in nearby:
                    item = self._segment_dict(row)
                    if item["segment_id"] not in ids:
                        item["evidence_relation"] = "neighbor"
                        result.append(item)
            return result

    def read_live_coach_evidence_span(
        self, meeting_id: str, *, segment_id: str,
        before: int = 1, after: int = 1,
    ) -> list[dict[str, Any]]:
        """Read one live transcript segment and a bounded current neighborhood.

        This is deliberately separate from keyword search: a search result is a
        locator, while this method is the host-owned read of the exact current
        revision that can be cited by a Pi run.  The meeting and live-state
        checks remain inside the persistence lock so a closed/tombstoned
        meeting cannot leak a late span.
        """
        meeting_id = _required(meeting_id, "meeting_id")
        segment_id = _required(segment_id, "segment_id")
        if any(isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3
               for value in (before, after)):
            raise ValueError("transcript span bounds must be integers between 0 and 3")
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,),
            ).fetchone()
            if meeting is None or meeting["state"] != "live":
                raise ValueError("coach evidence requires a live meeting")
            target = self._conn.execute(
                "SELECT transcript_seq FROM transcript_segments "
                "WHERE meeting_id = ? AND segment_id = ? "
                "AND duplicate_of_segment_id IS NULL",
                (meeting_id, segment_id),
            ).fetchone()
            if target is None:
                raise KeyError(f"transcript segment not found: {meeting_id}/{segment_id}")
            sequence = int(target["transcript_seq"])
            rows = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NULL AND transcript_seq BETWEEN ? AND ? "
                "ORDER BY transcript_seq ASC",
                (meeting_id, max(0, sequence - before), sequence + after),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                item = self._segment_dict(row)
                if item["segment_id"] != segment_id:
                    item["evidence_relation"] = "neighbor"
                result.append(item)
            return result

    def get_transcript_segment(
        self,
        meeting_id: str,
        segment_id: str,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        segment_id = _required(segment_id, "segment_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ?",
                (meeting_id, segment_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"transcript segment not found: {meeting_id}/{segment_id}")
        return self._segment_dict(row)

    def list_meetings_page(
        self,
        *,
        limit: int = 100,
        query: str = "",
        status: str = "all",
        before_updated_at_ms: int | None = None,
        before_meeting_id: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        limit = int(limit)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        normalized_query = " ".join(str(query or "").split())
        normalized_status = str(status or "all").strip().lower()
        history_now_ms = time.time_ns() // 1_000_000 if now_ms is None else max(0, int(now_ms))
        if normalized_status not in {"all", "live", "processing", "ready", "failed"}:
            raise ValueError("status must be all, live, processing, ready, or failed")
        clauses: list[str] = []
        parameters: list[Any] = []
        if normalized_query:
            escaped = normalized_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("m.title LIKE ? ESCAPE '\\'")
            parameters.append(f"%{escaped}%")
        active_review = (
            "EXISTS(SELECT 1 FROM jobs j WHERE j.meeting_id = m.id "
            "AND j.kind IN ('minutes', 'approach', 'index') "
            "AND j.status IN ('pending', 'running', 'retry_wait'))"
        )
        failed_review = (
            "EXISTS(SELECT 1 FROM jobs j WHERE j.meeting_id = m.id "
            "AND j.kind IN ('minutes', 'approach', 'index') "
            "AND j.status IN ('failed', 'cancelled'))"
        )
        active_import = (
            "EXISTS(SELECT 1 FROM recording_import_jobs i WHERE i.meeting_id = m.id "
            "AND i.status IN ('pending', 'running', 'retry_wait'))"
        )
        failed_import = (
            "EXISTS(SELECT 1 FROM recording_import_jobs i WHERE i.meeting_id = m.id "
            "AND i.status IN ('failed', 'cancelled'))"
        )
        if normalized_status == "live":
            clauses.append("m.state = 'live'")
        elif normalized_status == "processing":
            clauses.append(f"({active_review} OR {active_import})")
        elif normalized_status == "failed":
            clauses.append(f"({failed_review} OR {failed_import})")
        elif normalized_status == "ready":
            clauses.append("m.state != 'live'")
            clauses.append(f"NOT ({active_review})")
            clauses.append(f"NOT ({failed_review})")
            clauses.append(f"NOT ({active_import})")
            clauses.append(f"NOT ({failed_import})")
        if before_updated_at_ms is not None or before_meeting_id is not None:
            if before_updated_at_ms is None or not str(before_meeting_id or "").strip():
                raise ValueError("history cursor requires both timestamp and meeting id")
            clauses.append("(m.updated_at_ms < ? OR (m.updated_at_ms = ? AND m.id < ?))")
            parameters.extend(
                [
                    max(0, int(before_updated_at_ms)),
                    max(0, int(before_updated_at_ms)),
                    _required(str(before_meeting_id), "before_meeting_id"),
                ]
            )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT m.*, "
                "(SELECT COUNT(*) FROM transcript_segments t WHERE t.meeting_id = m.id "
                "AND t.duplicate_of_segment_id IS NULL) "
                "AS segment_count, "
                "(SELECT COUNT(*) FROM suggestions s WHERE s.meeting_id = m.id "
                "AND s.status = 'committed') AS suggestion_count, "
                "(SELECT COALESCE(SUM(a.duration_ms), 0) FROM audio_chunks a "
                "WHERE a.meeting_id = m.id) AS audio_duration_ms, "
                "EXISTS(SELECT 1 FROM minutes n WHERE n.meeting_id = m.id) AS has_minutes "
                f"FROM meetings m {where} ORDER BY m.updated_at_ms DESC, m.id DESC LIMIT ?",
                (*parameters, limit + 1),
            ).fetchall()
            visible = rows[:limit]
            meeting_ids = [str(row["id"]) for row in visible]
            job_rows = (
                self._conn.execute(
                    "SELECT * FROM jobs WHERE kind IN ('minutes', 'approach', 'index') "
                    f"AND meeting_id IN ({','.join('?' for _ in meeting_ids)}) "
                    "ORDER BY meeting_id, kind, created_at_ms DESC, rowid DESC",
                    meeting_ids,
                ).fetchall()
                if meeting_ids
                else []
            )
            import_job_rows = (
                self._conn.execute(
                    "SELECT * FROM recording_import_jobs "
                    f"WHERE meeting_id IN ({','.join('?' for _ in meeting_ids)}) "
                    "ORDER BY meeting_id",
                    meeting_ids,
                ).fetchall()
                if meeting_ids
                else []
            )
            recording_rows = (
                self._conn.execute(
                    "SELECT meeting_id, track, status, lease_until_ms, updated_at_ms "
                    "FROM recording_sessions "
                    f"WHERE meeting_id IN ({','.join('?' for _ in meeting_ids)}) "
                    "ORDER BY meeting_id, track, epoch",
                    meeting_ids,
                ).fetchall()
                if meeting_ids
                else []
            )
        review_jobs: dict[str, dict[str, dict[str, Any]]] = {}
        for job_row in job_rows:
            meeting_jobs = review_jobs.setdefault(str(job_row["meeting_id"]), {})
            kind = str(job_row["kind"])
            if kind not in meeting_jobs:
                meeting_jobs[kind] = self._job_status_summary(self._job_dict(job_row))
        import_jobs = {
            str(import_job_row["meeting_id"]): self._import_job_dict(import_job_row)
            for import_job_row in import_job_rows
        }
        recordings_by_meeting: dict[str, list[dict[str, Any]]] = {}
        for recording_row in recording_rows:
            recordings_by_meeting.setdefault(str(recording_row["meeting_id"]), []).append(dict(recording_row))
        meetings = [
            {
                **self._meeting_dict(row),
                "segment_count": int(row["segment_count"]),
                "suggestion_count": int(row["suggestion_count"]),
                "audio_duration_ms": int(row["audio_duration_ms"]),
                "has_minutes": bool(row["has_minutes"]),
                "review_jobs": review_jobs.get(str(row["id"]), {}),
                "capture": _capture_freshness_summary(
                    recordings_by_meeting.get(str(row["id"]), []),
                    meeting_state=str(row["state"]),
                    now_ms=history_now_ms,
                ),
                **({"import_job": import_jobs[str(row["id"])]} if str(row["id"]) in import_jobs else {}),
            }
            for row in visible
        ]
        last = visible[-1] if visible else None
        return {
            "meetings": meetings,
            "has_more": len(rows) > limit,
            "next_cursor": (
                {
                    "before_updated_at_ms": int(last["updated_at_ms"]),
                    "before_meeting_id": str(last["id"]),
                }
                if last is not None and len(rows) > limit
                else None
            ),
        }

    def list_meetings(self, *, limit: int = 100) -> list[dict[str, Any]]:
        return self.list_meetings_page(limit=limit)["meetings"]

    @staticmethod
    def mixed_recording_identity(
        meeting_id: str,
        sources: list[Mapping[str, Any]],
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_sources = []
        for source in sorted(sources, key=lambda item: str(item.get("track_id") or item.get("track") or "")):
            track_id = _required(
                str(source.get("track_id") or source.get("track") or ""),
                "source.track_id",
            )
            normalized_sources.append(
                {
                    "track_id": track_id,
                    "source": track_id,
                    "epoch": int(source["epoch"]),
                    "started_at_ms": int(source["started_at_ms"]),
                    "duration_ms": int(source["duration_ms"]),
                    "sample_rate_hz": int(source["sample_rate_hz"]),
                    "output_relative_path": _required(
                        str(source.get("output_relative_path") or ""),
                        "source.output_relative_path",
                    ),
                    "output_sha256": _required(
                        str(source.get("output_sha256") or ""),
                        "source.output_sha256",
                    ),
                }
            )
        if {source["track_id"] for source in normalized_sources} != DUAL_RECORDING_TRACKS:
            raise ValueError("mixed recording requires microphone and system_audio sources")
        source_fingerprint = hashlib.sha256(_json_dump(normalized_sources).encode("utf-8")).hexdigest()
        asset_id = f"mixed_{source_fingerprint[:24]}"
        return {
            "asset_id": asset_id,
            "source_fingerprint": source_fingerprint,
            "sources": normalized_sources,
            "output_relative_path": (f"audio_assets/{meeting_id}/derived/mixed/{asset_id}.wav"),
        }

    def register_mixed_recording_derivation(
        self,
        *,
        meeting_id: str,
        sources: list[Mapping[str, Any]],
        output: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any]:
        identity = self.mixed_recording_identity(meeting_id, sources)
        now_ms = max(0, int(now_ms))
        output_relative_path = _required(str(output.get("relative_path") or ""), "output.relative_path")
        if output_relative_path != identity["output_relative_path"]:
            raise ValueError("mixed output path does not match its stable asset identity")
        output_sha256 = _required(str(output.get("sha256") or ""), "output.sha256")
        if not re.fullmatch(r"[a-f0-9]{64}", output_sha256):
            raise ValueError("mixed output sha256 is invalid")
        sample_rate_hz = int(output.get("sample_rate_hz") or 0)
        duration_ms = int(output.get("duration_ms") or 0)
        file_size_bytes = int(output.get("file_size_bytes") or 0)
        timeline_start_ms = max(0, int(output.get("timeline_start_ms") or 0))
        if min(sample_rate_hz, duration_ms, file_size_bytes) <= 0:
            raise ValueError("mixed output dimensions must be positive")

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            for source in identity["sources"]:
                current = self._conn.execute(
                    "SELECT status, output_relative_path, output_sha256 FROM recording_sessions "
                    "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                    (meeting_id, source["track_id"], source["epoch"]),
                ).fetchone()
                if (
                    current is None
                    or current["status"] != "ready"
                    or current["output_relative_path"] != source["output_relative_path"]
                    or current["output_sha256"] != source["output_sha256"]
                ):
                    raise RuntimeError(f"source track changed before mixed asset registration: {source['track_id']}")
            existing = self._conn.execute(
                "SELECT * FROM recording_derivations WHERE asset_id = ?",
                (identity["asset_id"],),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    "INSERT INTO recording_derivations ("
                    "asset_id, meeting_id, kind, derivation, status, source_fingerprint, "
                    "sources_json, output_relative_path, output_sha256, sample_rate_hz, duration_ms, "
                    "file_size_bytes, timeline_start_ms, created_at_ms, updated_at_ms"
                    ") VALUES (?, ?, 'mixed', 'local_pcm16_timeline_mix', 'ready', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        identity["asset_id"],
                        meeting_id,
                        identity["source_fingerprint"],
                        _json_dump(identity["sources"]),
                        output_relative_path,
                        output_sha256,
                        sample_rate_hz,
                        duration_ms,
                        file_size_bytes,
                        timeline_start_ms,
                        now_ms,
                        now_ms,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM recording_derivations WHERE asset_id = ?",
                    (identity["asset_id"],),
                ).fetchone()
                derivation = self._recording_derivation_dict(row)
                self._append_event_locked(
                    meeting_id=meeting_id,
                    event_type="recording.mixed.ready",
                    aggregate_type="recording_derivation",
                    aggregate_id=identity["asset_id"],
                    occurred_at_ms=now_ms,
                    idempotency_key=f"recording.mixed.ready:{identity['source_fingerprint']}",
                    payload=derivation,
                    correlation_id=meeting_id,
                )
            else:
                if (
                    existing["status"] != "ready"
                    or existing["output_relative_path"] != output_relative_path
                    or existing["output_sha256"] != output_sha256
                ):
                    raise ValueError("mixed recording identity conflicts with stored output")
                derivation = self._recording_derivation_dict(existing)
        return derivation

    def list_recording_derivations(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_derivations WHERE meeting_id = ? ORDER BY created_at_ms, asset_id",
                (meeting_id,),
            ).fetchall()
        return [self._recording_derivation_dict(row) for row in rows]

    def get_recording_derivation(self, meeting_id: str, asset_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        asset_id = _required(asset_id, "asset_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recording_derivations WHERE meeting_id = ? AND asset_id = ?",
                (meeting_id, asset_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"recording derivation not found: {meeting_id}/{asset_id}")
        return self._recording_derivation_dict(row)

    def list_audio_chunks(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? ORDER BY track, epoch, chunk_seq",
                (meeting_id,),
            ).fetchall()
        return [self._audio_chunk_dict(row) for row in rows]

    def get_recording_session(
        self,
        meeting_id: str,
        *,
        track: str,
        epoch: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        epoch = int(epoch)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
        if row is None:
            raise KeyError(f"recording session not found: {meeting_id}/{track}/{epoch}")
        return self._recording_session_dict(row)

    def list_recording_sessions(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? ORDER BY track, epoch",
                (meeting_id,),
            ).fetchall()
        return [self._recording_session_dict(row) for row in rows]

    def list_recording_exports(
        self,
        *,
        meeting_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if meeting_id is None:
                rows = self._conn.execute("SELECT * FROM recording_exports ORDER BY created_at_ms, id").fetchall()
            else:
                meeting_id = _required(meeting_id, "meeting_id")
                rows = self._conn.execute(
                    "SELECT * FROM recording_exports WHERE meeting_id = ? ORDER BY created_at_ms, id",
                    (meeting_id,),
                ).fetchall()
        return [self._recording_export_dict(row) for row in rows]

    def list_events(
        self,
        meeting_id: str,
        *,
        after_seq: int = 0,
        limit: int = DEFAULT_EVENT_PAGE_LIMIT,
    ) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        after_seq = max(0, int(after_seq))
        limit = int(limit)
        if not 1 <= limit <= MAX_EVENT_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_EVENT_PAGE_LIMIT}")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM meeting_events WHERE meeting_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (meeting_id, after_seq, limit),
            ).fetchall()
        return [self._event_dict(row) for row in rows]

    def recent_coach_candidate_keys(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
    ) -> set[str]:
        """Return durable candidate identities used by the realtime cooldown."""

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' AND occurred_at_ms >= ? "
                "ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
        keys: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload_json"] or "{}")
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping) or not _coach_decision_has_pi_provider_attempt(
                decision
            ):
                continue
            # Only candidates actually sent on that Pi attempt consume
            # cooldown. Detected and suppressed events remain audit-only.
            for candidate in _eligible_coach_candidate_events(decision):
                candidate_key = candidate.get("candidate_key")
                if isinstance(candidate_key, str) and candidate_key.strip():
                    keys.add(candidate_key.strip())
            candidate_key = decision.get("candidate_key")
            if isinstance(candidate_key, str) and candidate_key.strip():
                keys.add(candidate_key.strip())
        return keys

    def recent_local_reflex_kinds(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
    ) -> set[str]:
        """Return only locally projected intervention kinds for their own cooldown."""

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' AND occurred_at_ms >= ? "
                "ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
        kinds: set[str] = set()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping) or payload.get("source") != "local_reflex":
                continue
            decision = payload.get("coach_decision")
            intervention = payload.get("coach_intervention")
            if (
                not isinstance(decision, Mapping)
                or not isinstance(intervention, Mapping)
                or decision.get("status") != "intervention"
                or decision.get("origin") != "local_reflex"
                or decision.get("pi_provider_attempted") is not False
            ):
                continue
            local_reflex_kind = str(
                intervention.get("local_reflex_kind")
                or decision.get("local_reflex_kind")
                or ""
            ).strip()
            event_type = str(intervention.get("event_type") or "").strip()
            if _LOCAL_REFLEX_EVENT_TYPES.get(local_reflex_kind) == event_type:
                kinds.add(local_reflex_kind)
        return kinds

    def active_local_reflex_kind(
        self,
        meeting_id: str,
        *,
        now_ms: int,
        limit: int = 64,
    ) -> str | None:
        """Return the latest coach decision's active local-reflex kind, if any.

        Historical local cards are append-only, so a time-bounded scan alone
        cannot tell whether a newer decision superseded one. Cooldown may
        suppress work only when the latest explicit coach decision is itself
        a still-valid, retained local intervention.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' ORDER BY seq DESC LIMIT ?",
                (meeting_id, limit),
            ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
            if not isinstance(payload, Mapping):
                return None
            decision = payload.get("coach_decision")
            if not isinstance(decision, Mapping):
                continue
            intervention = payload.get("coach_intervention")
            if not isinstance(intervention, Mapping):
                return None
            local_reflex_kind = str(
                decision.get("local_reflex_kind") or ""
            ).strip()
            intervention_kind = str(
                intervention.get("local_reflex_kind") or ""
            ).strip()
            event_type = str(intervention.get("event_type") or "").strip()
            valid_until_ms = _timing_ms(decision.get("valid_until_ms"))
            intervention_valid_until_ms = _timing_ms(
                intervention.get("valid_until_ms")
            )
            if (
                payload.get("source") != "local_reflex"
                or payload.get("llm_called") is not False
                or payload.get("llm_call_status") != "not_called"
                or payload.get("origin") != "local_reflex"
                or payload.get("runtime_used") != "local_reflex"
                or payload.get("pi_provider_attempted") is not False
                or decision.get("origin") != "local_reflex"
                or decision.get("runtime_used") != "local_reflex"
                or decision.get("pi_provider_attempted") is not False
                or decision.get("status") != "intervention"
                or decision.get("lifecycle_action") != "retain"
                or decision.get("superseded_by") is not None
                or intervention.get("origin") != "local_reflex"
                or intervention.get("runtime_used") != "local_reflex"
                or intervention.get("pi_provider_attempted") is not False
                or intervention.get("status") != "intervention"
                or intervention.get("lifecycle_action") != "retain"
                or intervention.get("superseded_by") is not None
                or not local_reflex_kind
                or intervention_kind != local_reflex_kind
                or _LOCAL_REFLEX_EVENT_TYPES.get(local_reflex_kind) != event_type
                or valid_until_ms is None
                or intervention_valid_until_ms != valid_until_ms
                or valid_until_ms <= now_ms
            ):
                return None
            return local_reflex_kind
        return None

    def recent_coach_episode_priorities(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
        now_ms: int | None = None,
    ) -> dict[str, int]:
        """Return the highest attempted priority for each durable Pi episode.

        In-flight reservations are included alongside applied decisions. This
        matters after a worker restart: a Provider call may have started before
        its ``meeting.intelligence.applied`` event was committed.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        normalized_now_ms = (
            max(0, int(now_ms))
            if now_ms is not None
            else time.time_ns() // 1_000_000
        )
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' AND occurred_at_ms >= ? "
                "ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
            active_reservations = self._active_realtime_provider_reservations_locked(
                meeting_id,
                now_ms=normalized_now_ms,
            )

        priorities: dict[str, int] = {}
        for row in rows:
            payload = json.loads(row["payload_json"] or "{}")
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping) or not _coach_decision_has_pi_provider_attempt(
                decision
            ):
                continue
            for candidate in _eligible_coach_candidate_events(decision):
                episode_id = candidate.get("episode_id")
                raw_priority = candidate.get("candidate_priority")
                if not isinstance(episode_id, str) or not episode_id.strip():
                    continue
                if isinstance(raw_priority, bool):
                    continue
                try:
                    priority = int(raw_priority)
                except (TypeError, ValueError, OverflowError):
                    continue
                if priority < 0:
                    continue
                normalized_episode_id = episode_id.strip()
                priorities[normalized_episode_id] = max(
                    priority,
                    priorities.get(normalized_episode_id, priority),
                )
        for reservation in active_reservations.values():
            raw_priority = reservation.get("priority")
            if isinstance(raw_priority, bool):
                continue
            try:
                priority = int(raw_priority)
            except (TypeError, ValueError, OverflowError):
                continue
            if priority < 0:
                continue
            for raw_episode_id in reservation.get("episode_ids") or []:
                episode_id = str(raw_episode_id or "").strip()
                if episode_id:
                    priorities[episode_id] = max(priority, priorities.get(episode_id, priority))
        return priorities

    def recent_coach_episode_descriptors(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return attempted episode lineage for bounded cross-window matching.

        This contains no transcript text. Applied Pi decisions are bounded by
        ``since_ms``; in-flight reservations additionally remain visible only
        until their durable TTL, mirroring the cooldown source exactly.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        normalized_now_ms = (
            max(0, int(now_ms))
            if now_ms is not None
            else time.time_ns() // 1_000_000
        )
        with self._lock:
            rows = self._conn.execute(
                "SELECT occurred_at_ms, payload_json FROM meeting_events "
                "WHERE meeting_id = ? AND type = 'meeting.intelligence.applied' "
                "AND occurred_at_ms >= ? ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
            active_reservations = self._active_realtime_provider_reservations_locked(
                meeting_id,
                now_ms=normalized_now_ms,
            )

        descriptors: dict[str, dict[str, Any]] = {}

        def retain(raw: Any, *, attempted_at_ms: Any) -> None:
            descriptor = _normalized_coach_episode_descriptor(raw)
            normalized_attempted_at_ms = _timing_ms(attempted_at_ms)
            if descriptor is None or normalized_attempted_at_ms is None:
                return
            episode_id = str(descriptor["episode_id"])
            previous = descriptors.get(episode_id)
            previous_attempted_at_ms = (
                int(previous["attempted_at_ms"])
                if previous is not None
                else -1
            )
            if normalized_attempted_at_ms < previous_attempted_at_ms:
                return
            descriptors[episode_id] = {
                **descriptor,
                "attempted_at_ms": normalized_attempted_at_ms,
            }

        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping) or not _coach_decision_has_pi_provider_attempt(
                decision
            ):
                continue
            for candidate in _eligible_coach_candidate_events(decision):
                retain(candidate, attempted_at_ms=row["occurred_at_ms"])
        for reservation in active_reservations.values():
            for descriptor in reservation.get("episode_descriptors") or []:
                retain(descriptor, attempted_at_ms=reservation.get("reserved_at_ms"))
        return sorted(
            descriptors.values(),
            key=lambda item: (int(item["attempted_at_ms"]), item["episode_id"]),
            reverse=True,
        )

    def list_event_page(
        self,
        meeting_id: str,
        *,
        after_seq: int = 0,
        limit: int = DEFAULT_EVENT_PAGE_LIMIT,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        after_seq = max(0, int(after_seq))
        limit = int(limit)
        if not 1 <= limit <= MAX_EVENT_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_EVENT_PAGE_LIMIT}")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM meeting_events WHERE meeting_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (meeting_id, after_seq, limit + 1),
            ).fetchall()
        has_more = len(rows) > limit
        visible = rows[:limit]
        events = [self._event_dict(row) for row in visible]
        next_after_seq = int(events[-1]["seq"]) if events else after_seq
        return {
            "meeting_id": meeting_id,
            "after_seq": after_seq,
            "last_seq": next_after_seq,
            "events": events,
            "has_more": has_more,
            "next_after_seq": next_after_seq,
        }

    def list_chapters(self, meeting_id: str, *, query: str = "") -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_query = " ".join(str(query or "").split()).casefold()
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            rows = self._conn.execute(
                "SELECT paragraph.*, GROUP_CONCAT(mapping.checkpoint_id, char(31)) AS checkpoint_ids "
                "FROM semantic_paragraphs paragraph LEFT JOIN semantic_paragraph_checkpoints mapping "
                "ON mapping.meeting_id = paragraph.meeting_id AND mapping.paragraph_id = paragraph.paragraph_id "
                "WHERE paragraph.meeting_id = ? GROUP BY paragraph.meeting_id, paragraph.paragraph_id "
                "ORDER BY paragraph.start_ms, paragraph.paragraph_id",
                (meeting_id,),
            ).fetchall()
        groups: list[list[sqlite3.Row]] = []
        for row in rows:
            current = groups[-1] if groups else None
            current_start = int(current[0]["start_ms"] or 0) if current else 0
            row_start = int(row["start_ms"] or current_start)
            if current is None or len(current) >= 6 or row_start - current_start >= 5 * 60_000:
                groups.append([row])
            else:
                current.append(row)
        chapters: list[dict[str, Any]] = []
        for index, group in enumerate(groups, start=1):
            text = "\n".join(str(row["text"] or "").strip() for row in group if str(row["text"] or "").strip())
            if normalized_query and normalized_query not in text.casefold():
                continue
            checkpoint_ids = [
                checkpoint_id
                for row in group
                for checkpoint_id in str(row["checkpoint_ids"] or "").split(chr(31))
                if checkpoint_id
            ]
            first = group[0]
            title_source = re.split(r"[。！？!?；;\n]", text, maxsplit=1)[0].strip()
            chapters.append(
                {
                    "chapter_id": _stable_id("chapter", meeting_id, str(first["paragraph_id"])),
                    "index": index,
                    "title": title_source[:36] or f"第 {index} 章",
                    "text": text,
                    "start_ms": first["start_ms"],
                    "end_ms": group[-1]["end_ms"],
                    "paragraph_ids": [str(row["paragraph_id"]) for row in group],
                    "evidence_segment_ids": checkpoint_ids,
                }
            )
        return {"meeting_id": meeting_id, "query": query, "chapters": chapters}

    def create_ask_turn(
        self,
        *,
        meeting_id: str,
        thread_id: str,
        user_message_id: str,
        assistant_message_id: str,
        question: str,
        scope: str,
        evidence: list[dict[str, Any]],
        now_ms: int,
        input_context: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        thread_id = _required(thread_id, "thread_id")
        user_message_id = _required(user_message_id, "user_message_id")
        assistant_message_id = _required(assistant_message_id, "assistant_message_id")
        question = _required(question, "question")
        if len(question) > 4_000:
            raise ValueError("question must not exceed 4000 characters")
        scope = _required(scope, "scope")
        if scope not in {"selection", "recent", "chapter", "meeting", "project"}:
            raise ValueError("unsupported Ask AI scope")
        evidence_json = json.dumps(evidence, ensure_ascii=False, separators=(",", ":"))
        if len(evidence_json.encode("utf-8")) > 256 * 1024:
            raise ValueError("Ask AI evidence is too large")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            existing_thread = self._conn.execute(
                "SELECT meeting_id FROM ask_threads WHERE thread_id = ?",
                (thread_id,),
            ).fetchone()
            if existing_thread is not None and str(existing_thread["meeting_id"]) != meeting_id:
                raise ValueError("Ask AI thread belongs to a different meeting")
            self._conn.execute(
                "INSERT INTO ask_threads (thread_id, meeting_id, title, created_at_ms, updated_at_ms) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(thread_id) DO UPDATE SET updated_at_ms = excluded.updated_at_ms",
                (thread_id, meeting_id, question[:80], now_ms, now_ms),
            )
            self._conn.execute(
                "INSERT INTO ask_messages (message_id, thread_id, meeting_id, role, content, scope, "
                "evidence_json, status, created_at_ms, updated_at_ms) VALUES (?, ?, ?, 'user', ?, ?, ?, "
                "'completed', ?, ?)",
                (user_message_id, thread_id, meeting_id, question, scope, evidence_json, now_ms, now_ms),
            )
            self._conn.execute(
                "INSERT INTO ask_messages (message_id, thread_id, meeting_id, role, content, scope, "
                "evidence_json, status, created_at_ms, updated_at_ms) VALUES (?, ?, ?, 'assistant', '', ?, ?, "
                "'pending', ?, ?)",
                (assistant_message_id, thread_id, meeting_id, scope, evidence_json, now_ms + 1, now_ms + 1),
            )
            rows = self._conn.execute(
                "SELECT * FROM ask_messages WHERE message_id IN (?, ?) ORDER BY created_at_ms, role DESC",
                (user_message_id, assistant_message_id),
            ).fetchall()
            if input_context:
                self._conn.execute("UPDATE ask_messages SET input_context_json=? WHERE message_id IN (?,?)",
                                   (json.dumps(dict(input_context), ensure_ascii=False), user_message_id, assistant_message_id))
                rows = self._conn.execute("SELECT * FROM ask_messages WHERE message_id IN (?,?) ORDER BY created_at_ms,role DESC",
                                          (user_message_id, assistant_message_id)).fetchall()
        return {"thread_id": thread_id, "messages": [self._ask_message_dict(row) for row in rows]}

    def finish_ask_message(
        self,
        *,
        meeting_id: str,
        message_id: str,
        content: str,
        now_ms: int,
        error_class: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        message_id = _required(message_id, "message_id")
        normalized_content = str(content or "").strip()
        status = "failed" if error_class else "completed"
        if status == "completed" and not normalized_content:
            raise ValueError("assistant response must not be empty")
        with self._write_transaction():
            if error_class is None:
                source_row = self._conn.execute(
                    "SELECT evidence_json,input_context_json FROM ask_messages WHERE meeting_id=? AND message_id=? AND role='assistant' AND status='pending'",
                    (meeting_id, message_id),
                ).fetchone()
                if source_row is not None and source_evidence_state(self._conn, meeting_id, json.loads(source_row["evidence_json"] or "[]")) == "stale":
                    status, error_class = "failed", "EvidenceSuperseded"
                if source_row is not None:
                    from .user_memory import input_context_state
                    if input_context_state(self._conn, meeting_id, json.loads(source_row["input_context_json"] or "{}")) == "stale":
                        status, error_class = "failed", "InputContextSuperseded"
            result = self._conn.execute(
                "UPDATE ask_messages SET content = ?, status = ?, error_class = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND message_id = ? AND role = 'assistant' AND status = 'pending'",
                (normalized_content, status, str(error_class or "") or None, max(0, int(now_ms)), meeting_id, message_id),
            )
            if result.rowcount != 1:
                raise KeyError(f"pending Ask AI message not found: {message_id}")
            row = self._conn.execute("SELECT * FROM ask_messages WHERE message_id = ?", (message_id,)).fetchone()
            self._conn.execute(
                "UPDATE ask_threads SET updated_at_ms = ? WHERE thread_id = ?",
                (max(0, int(now_ms)), row["thread_id"]),
            )
        return self._ask_message_dict(row)

    def list_ask_threads(self, meeting_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            thread_rows = self._conn.execute(
                "SELECT * FROM ask_threads WHERE meeting_id = ? ORDER BY updated_at_ms, thread_id",
                (meeting_id,),
            ).fetchall()
            message_rows = self._conn.execute(
                "SELECT * FROM ask_messages WHERE meeting_id = ? ORDER BY created_at_ms, message_id",
                (meeting_id,),
            ).fetchall()
        by_thread: dict[str, list[dict[str, Any]]] = {}
        for row in message_rows:
            by_thread.setdefault(str(row["thread_id"]), []).append(self._ask_message_dict(row))
        return {
            "meeting_id": meeting_id,
            "threads": [
                {
                    "thread_id": row["thread_id"],
                    "title": row["title"],
                    "created_at_ms": int(row["created_at_ms"]),
                    "updated_at_ms": int(row["updated_at_ms"]),
                    "messages": by_thread.get(str(row["thread_id"]), []),
                }
                for row in thread_rows
            ],
        }

    def pin_ask_message(self, meeting_id: str, message_id: str, pinned_kind: str | None, *, now_ms: int) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        message_id = _required(message_id, "message_id")
        normalized_kind = str(pinned_kind or "").strip() or None
        if normalized_kind not in {None, "note", "fact", "action_item"}:
            raise ValueError("unsupported pinned_kind")
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE ask_messages SET pinned_kind = ?, updated_at_ms = ? WHERE meeting_id = ? "
                "AND message_id = ? AND role = 'assistant' AND status = 'completed'",
                (normalized_kind, max(0, int(now_ms)), meeting_id, message_id),
            )
            if result.rowcount != 1:
                raise KeyError(f"completed Ask AI message not found: {message_id}")
            row = self._conn.execute("SELECT * FROM ask_messages WHERE message_id = ?", (message_id,)).fetchone()
        return self._ask_message_dict(row)

    def _migrate_pinned_ask_notes(self) -> None:
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT * FROM ask_messages WHERE role = 'assistant' AND status = 'completed' "
                "AND pinned_kind = 'note' ORDER BY created_at_ms, message_id"
            ).fetchall()
            for row in rows:
                note_id = _stable_id("note", "ask", str(row["message_id"]))
                body = str(row["content"] or "").strip()
                if not body:
                    continue
                title = re.split(r"[。！？!?\n]", body, maxsplit=1)[0].strip()[:MAX_NOTE_TITLE_CHARACTERS]
                self._conn.execute(
                    "INSERT OR IGNORE INTO meeting_notes ("
                    "note_id, meeting_id, title, body, source_kind, source_message_id, version, status, "
                    "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, 'ask_ai', ?, 1, 'active', ?, ?)",
                    (
                        note_id,
                        row["meeting_id"],
                        title or "AI 会议笔记",
                        body,
                        row["message_id"],
                        int(row["created_at_ms"]),
                        int(row["updated_at_ms"]),
                    ),
                )
                try:
                    evidence = json.loads(row["evidence_json"] or "[]")
                except (TypeError, ValueError, json.JSONDecodeError):
                    evidence = []
                if not isinstance(evidence, list):
                    evidence = []
                for ordinal, item in enumerate(evidence[:MAX_NOTE_EVIDENCE_ITEMS]):
                    if not isinstance(item, Mapping):
                        continue
                    segment_id = str(item.get("segment_id") or "").strip()
                    quote = str(item.get("quote") or "").strip()
                    if not segment_id or not quote:
                        continue
                    self._conn.execute(
                        "INSERT OR IGNORE INTO meeting_note_evidence ("
                        "note_id, ordinal, source_meeting_id, segment_id, transcript_seq, start_ms, end_ms, quote"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            note_id,
                            ordinal,
                            row["meeting_id"],
                            segment_id,
                            item.get("transcript_seq"),
                            item.get("start_ms"),
                            item.get("end_ms"),
                            quote[:MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS],
                        ),
                    )

    @staticmethod
    def _normalize_note_evidence(
        evidence: Any,
        *,
        default_meeting_id: str | None,
    ) -> list[dict[str, Any]]:
        if evidence is None:
            return []
        if not isinstance(evidence, list) or len(evidence) > MAX_NOTE_EVIDENCE_ITEMS:
            raise ValueError(f"evidence must contain at most {MAX_NOTE_EVIDENCE_ITEMS} items")
        normalized: list[dict[str, Any]] = []
        for index, item in enumerate(evidence):
            if not isinstance(item, Mapping):
                raise ValueError(f"evidence[{index}] must be an object")
            segment_id = _required(str(item.get("segment_id") or ""), f"evidence[{index}].segment_id")
            quote = _required(str(item.get("quote") or ""), f"evidence[{index}].quote")
            if len(quote) > MAX_NOTE_EVIDENCE_QUOTE_CHARACTERS:
                raise ValueError(f"evidence[{index}].quote is too long")
            transcript_seq = item.get("transcript_seq")
            if transcript_seq is not None:
                transcript_seq = _positive_int_or_error(transcript_seq, f"evidence[{index}].transcript_seq")
            start_ms = item.get("start_ms")
            end_ms = item.get("end_ms")
            start_ms = None if start_ms is None else max(0, int(start_ms))
            end_ms = None if end_ms is None else max(0, int(end_ms))
            if start_ms is not None and end_ms is not None and end_ms < start_ms:
                raise ValueError(f"evidence[{index}] has an invalid time range")
            source_meeting_id = str(item.get("meeting_id") or default_meeting_id or "").strip() or None
            normalized.append(
                {
                    "source_meeting_id": source_meeting_id,
                    "segment_id": segment_id,
                    "transcript_seq": transcript_seq,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "quote": quote,
                }
            )
        return normalized

    def create_note(
        self,
        *,
        note_id: str,
        meeting_id: str | None,
        title: str,
        body: str,
        source_kind: str,
        source_message_id: str | None,
        evidence: Any,
        now_ms: int,
    ) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        normalized_meeting_id = str(meeting_id or "").strip() or None
        normalized_body = _required(body, "body")
        if len(normalized_body.encode("utf-8")) > MAX_NOTE_BODY_BYTES:
            raise ValueError("note body is too large")
        normalized_title = " ".join(str(title or "").split()).strip()
        if not normalized_title:
            normalized_title = re.split(r"[。！？!?\n]", normalized_body, maxsplit=1)[0].strip()
        if not normalized_title:
            normalized_title = "未命名笔记"
        if len(normalized_title) > MAX_NOTE_TITLE_CHARACTERS:
            raise ValueError(f"title must not exceed {MAX_NOTE_TITLE_CHARACTERS} characters")
        normalized_source_kind = str(source_kind or "").strip()
        if normalized_source_kind not in {"selection", "ask_ai", "manual"}:
            raise ValueError("unsupported note source_kind")
        normalized_source_message_id = str(source_message_id or "").strip() or None
        normalized_evidence = self._normalize_note_evidence(
            evidence,
            default_meeting_id=normalized_meeting_id,
        )
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            if normalized_source_message_id:
                existing = self._conn.execute(
                    "SELECT * FROM meeting_notes WHERE source_message_id = ?",
                    (normalized_source_message_id,),
                ).fetchone()
                if existing is not None:
                    evidence_rows = self._conn.execute(
                        "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                        (existing["note_id"],),
                    ).fetchall()
                    return self._note_dict(existing, evidence_rows=evidence_rows)
            if normalized_meeting_id and self._conn.execute(
                "SELECT 1 FROM meetings WHERE id = ?", (normalized_meeting_id,)
            ).fetchone() is None:
                raise KeyError(f"meeting not found: {normalized_meeting_id}")
            if normalized_source_message_id:
                message = self._conn.execute(
                    "SELECT meeting_id, role, status, evidence_json FROM ask_messages WHERE message_id = ?",
                    (normalized_source_message_id,),
                ).fetchone()
                if message is None or message["role"] != "assistant" or message["status"] != "completed":
                    raise KeyError(f"completed Ask AI message not found: {normalized_source_message_id}")
                if normalized_meeting_id and str(message["meeting_id"]) != normalized_meeting_id:
                    raise ValueError("Ask AI message belongs to a different meeting")
                if source_evidence_state(self._conn, str(message["meeting_id"]), json.loads(message["evidence_json"] or "[]")) == "stale":
                    raise ValueError("回答来源已经变化，请重新核对后保存笔记")
            self._conn.execute(
                "INSERT INTO meeting_notes ("
                "note_id, meeting_id, title, body, source_kind, source_message_id, version, status, "
                "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, 1, 'active', ?, ?)",
                (
                    note_id,
                    normalized_meeting_id,
                    normalized_title,
                    normalized_body,
                    normalized_source_kind,
                    normalized_source_message_id,
                    now_ms,
                    now_ms,
                ),
            )
            for ordinal, item in enumerate(normalized_evidence):
                self._conn.execute(
                    "INSERT INTO meeting_note_evidence ("
                    "note_id, ordinal, source_meeting_id, segment_id, transcript_seq, start_ms, end_ms, quote"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        note_id,
                        ordinal,
                        item["source_meeting_id"],
                        item["segment_id"],
                        item["transcript_seq"],
                        item["start_ms"],
                        item["end_ms"],
                        item["quote"],
                    ),
                )
            row = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            evidence_rows = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
        return self._note_dict(row, evidence_rows=evidence_rows)

    def get_note(self, note_id: str) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        with self._lock:
            row = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            if row is None:
                raise KeyError(f"note not found: {note_id}")
            evidence_rows = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
        return self._note_dict(row, evidence_rows=evidence_rows)

    def list_notes(
        self,
        *,
        meeting_id: str | None = None,
        status: str = "active",
        query: str = "",
        before_updated_at_ms: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        normalized_meeting_id = str(meeting_id or "").strip() or None
        normalized_status = str(status or "active").strip()
        if normalized_status not in {"active", "archived", "deleted", "all"}:
            raise ValueError("unsupported note status")
        normalized_query = " ".join(str(query or "").split()).casefold()
        limit = int(limit)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        clauses: list[str] = []
        parameters: list[Any] = []
        if normalized_meeting_id:
            clauses.append("meeting_id = ?")
            parameters.append(normalized_meeting_id)
        if normalized_status != "all":
            clauses.append("status = ?")
            parameters.append(normalized_status)
        if normalized_query:
            clauses.append("(LOWER(title) LIKE ? OR LOWER(body) LIKE ?)")
            like = f"%{normalized_query}%"
            parameters.extend((like, like))
        if before_updated_at_ms is not None:
            clauses.append("updated_at_ms < ?")
            parameters.append(max(0, int(before_updated_at_ms)))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM meeting_notes" + where + " ORDER BY updated_at_ms DESC, note_id LIMIT ?",
                (*parameters, limit),
            ).fetchall()
            note_ids = [str(row["note_id"]) for row in rows]
            evidence_rows = self._conn.execute(
                f"SELECT * FROM meeting_note_evidence WHERE note_id IN ({','.join('?' for _ in note_ids)}) "
                "ORDER BY note_id, ordinal",
                note_ids,
            ).fetchall() if note_ids else []
        evidence_by_note: dict[str, list[sqlite3.Row]] = {}
        for evidence_row in evidence_rows:
            evidence_by_note.setdefault(str(evidence_row["note_id"]), []).append(evidence_row)
        return {
            "notes": [
                self._note_dict(row, evidence_rows=evidence_by_note.get(str(row["note_id"]), []))
                for row in rows
            ],
            "limit": limit,
        }

    def list_notes_page(
        self, *, meeting_id: str | None = None, status: str = "active", query: str = "",
        limit: int = 100, cursor: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """A timestamp plus ID cursor keeps notes sharing a timestamp on distinct pages."""
        if status not in {"active", "archived", "deleted", "all"}:
            raise ValueError("unsupported note status")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id:
            clauses.append("meeting_id=?")
            parameters.append(meeting_id)
        if status != "all":
            clauses.append("status=?")
            parameters.append(status)
        if query.strip():
            clauses.append("(instr(lower(title),lower(?))>0 OR instr(lower(body),lower(?))>0)")
            parameters.extend((query.strip()[:200], query.strip()[:200]))
        if cursor is not None:
            if (not isinstance(cursor, Mapping) or set(cursor) != {"id", "updated_at_ms"}
                    or not isinstance(cursor["id"], str) or not 1 <= len(cursor["id"]) <= 200
                    or any(ord(character) < 32 for character in cursor["id"])
                    or isinstance(cursor["updated_at_ms"], bool) or not isinstance(cursor["updated_at_ms"], int)
                    or not 0 <= cursor["updated_at_ms"] < 2**63):
                raise ValueError("invalid note cursor")
            clauses.append("(updated_at_ms<? OR (updated_at_ms=? AND note_id<?))")
            parameters.extend((cursor["updated_at_ms"], cursor["updated_at_ms"], cursor["id"]))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._lock:
            fetched = self._conn.execute("SELECT * FROM meeting_notes" + where
                                         + " ORDER BY updated_at_ms DESC,note_id DESC LIMIT ?", (*parameters, limit + 1)).fetchall()
            rows = fetched[:limit]
            note_ids = [row["note_id"] for row in rows]
            evidence = self._conn.execute("SELECT * FROM meeting_note_evidence WHERE note_id IN ("
                                         + ",".join("?" for _ in note_ids) + ") ORDER BY note_id,ordinal", note_ids).fetchall() if note_ids else []
            evidence_by_note: dict[str, list[sqlite3.Row]] = {}
            for row in evidence:
                evidence_by_note.setdefault(row["note_id"], []).append(row)
            items = [self._note_dict(row, evidence_rows=evidence_by_note.get(row["note_id"], [])) for row in rows]
        more = len(fetched) > limit
        return {"items": items, "has_more": more,
                "next_cursor": {"id": rows[-1]["note_id"], "updated_at_ms": rows[-1]["updated_at_ms"]} if more else None}

    def update_note(
        self,
        note_id: str,
        *,
        expected_version: int,
        title: Any = None,
        body: Any = None,
        status: Any = None,
        now_ms: int,
    ) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        expected_version = _positive_int_or_error(expected_version, "expected_version")
        with self._write_transaction():
            row = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            if row is None:
                raise KeyError(f"note not found: {note_id}")
            if int(row["version"]) != expected_version:
                raise ValueError("note version conflict")
            next_title = str(row["title"]) if title is None else " ".join(str(title).split()).strip()
            next_body = str(row["body"]) if body is None else str(body).strip()
            next_status = str(row["status"]) if status is None else str(status).strip()
            if not next_title or len(next_title) > MAX_NOTE_TITLE_CHARACTERS:
                raise ValueError("note title is invalid")
            if not next_body or len(next_body.encode("utf-8")) > MAX_NOTE_BODY_BYTES:
                raise ValueError("note body is invalid")
            if next_status not in {"active", "archived", "deleted"}:
                raise ValueError("unsupported note status")
            self._conn.execute(
                "UPDATE meeting_notes SET title = ?, body = ?, status = ?, version = version + 1, "
                "updated_at_ms = ? WHERE note_id = ?",
                (next_title, next_body, next_status, max(0, int(now_ms)), note_id),
            )
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "note", note_id, max(0, int(now_ms)))
            updated = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            evidence_rows = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
        return self._note_dict(updated, evidence_rows=evidence_rows)

    def add_note_evidence(self, note_id: str, evidence: Any, *, now_ms: int) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        with self._write_transaction():
            note = self._conn.execute("SELECT * FROM meeting_notes WHERE note_id = ?", (note_id,)).fetchone()
            if note is None:
                raise KeyError(f"note not found: {note_id}")
            normalized = self._normalize_note_evidence(evidence, default_meeting_id=note["meeting_id"])
            existing_count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM meeting_note_evidence WHERE note_id = ?",
                    (note_id,),
                ).fetchone()[0]
            )
            if existing_count + len(normalized) > MAX_NOTE_EVIDENCE_ITEMS:
                raise ValueError(f"a note may contain at most {MAX_NOTE_EVIDENCE_ITEMS} evidence items")
            ordinal = int(
                self._conn.execute(
                    "SELECT COALESCE(MAX(ordinal), -1) + 1 FROM meeting_note_evidence WHERE note_id = ?",
                    (note_id,),
                ).fetchone()[0]
            )
            for item in normalized:
                self._conn.execute(
                    "INSERT INTO meeting_note_evidence ("
                    "note_id, ordinal, source_meeting_id, segment_id, transcript_seq, start_ms, end_ms, quote"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        note_id,
                        ordinal,
                        item["source_meeting_id"],
                        item["segment_id"],
                        item["transcript_seq"],
                        item["start_ms"],
                        item["end_ms"],
                        item["quote"],
                    ),
                )
                ordinal += 1
            self._conn.execute(
                "UPDATE meeting_notes SET version = version + 1, updated_at_ms = ? WHERE note_id = ?",
                (max(0, int(now_ms)), note_id),
            )
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "note", note_id, max(0, int(now_ms)))
        return self.get_note(note_id)

    def delete_note_evidence(self, note_id: str, ordinal: int, *, now_ms: int) -> dict[str, Any]:
        note_id = _required(note_id, "note_id")
        ordinal = int(ordinal)
        with self._write_transaction():
            result = self._conn.execute(
                "DELETE FROM meeting_note_evidence WHERE note_id = ? AND ordinal = ?",
                (note_id, ordinal),
            )
            if result.rowcount != 1:
                raise KeyError(f"note evidence not found: {note_id}/{ordinal}")
            remaining = self._conn.execute(
                "SELECT * FROM meeting_note_evidence WHERE note_id = ? ORDER BY ordinal",
                (note_id,),
            ).fetchall()
            for next_ordinal, row in enumerate(remaining):
                if int(row["ordinal"]) != next_ordinal:
                    self._conn.execute(
                        "UPDATE meeting_note_evidence SET ordinal = ? WHERE note_id = ? AND ordinal = ?",
                        (next_ordinal, note_id, int(row["ordinal"])),
                    )
            self._conn.execute(
                "UPDATE meeting_notes SET version = version + 1, updated_at_ms = ? WHERE note_id = ?",
                (max(0, int(now_ms)), note_id),
            )
            from .source_library_provenance import invalidate_bound_sources

            invalidate_bound_sources(self._conn, "note", note_id, max(0, int(now_ms)))
        return self.get_note(note_id)

    def _upsert_agent_work_item_locked(
        self,
        *,
        meeting_id: str,
        job_id: str,
        decision: Mapping[str, Any],
        intervention: Mapping[str, Any] | None,
        now_ms: int,
        current_seq: int,
        fallback_segment_id: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Persist the business item behind one coach decision.

        Coach events are an append-only audit trail, but workers need a small
        queryable projection that survives a process restart. This method is
        intentionally called inside the intelligence projection transaction so
        an item and its formal decision can never diverge.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        if not isinstance(decision, Mapping):
            raise IntelligenceProjectionError("agent work item requires a coach decision")
        now_ms = max(0, int(now_ms))
        current_seq = max(0, int(current_seq))
        self._raise_if_tombstoned_locked(meeting_id)

        decision_id = str(decision.get("decision_id") or "").strip() or None
        job = self._conn.execute("SELECT request_context_json FROM jobs WHERE id=? AND meeting_id=?", (job_id, meeting_id)).fetchone()
        metadata = json.loads(job["request_context_json"] or "{}") if job is not None else {}
        if metadata.get("profile") == "participation":
            return self._complete_discussion_locked(meeting_id=meeting_id, job_id=job_id, metadata=metadata,
                                                    decision=decision, intervention=intervention,
                                                    now_ms=now_ms, current_seq=current_seq)
        lifecycle_refresh = bool(decision.get("lifecycle_refresh"))
        previous_decision_id = (
            str(decision.get("lifecycle_refresh_previous_decision_id") or "").strip()
            if lifecycle_refresh
            else ""
        )
        candidates = _eligible_coach_candidate_events(decision)
        candidate_key = str(decision.get("candidate_key") or "").strip()
        if not candidate_key and candidates:
            candidate_key = str(candidates[0].get("candidate_key") or "").strip()
        if not candidate_key:
            candidate_key = str(decision.get("candidate_event") or "").strip()
        if not candidate_key:
            candidate_key = f"job:{job_id}"

        existing: sqlite3.Row | None = None
        if previous_decision_id:
            existing = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? "
                "AND latest_decision_id = ? ORDER BY updated_at_ms DESC LIMIT 1",
                (meeting_id, previous_decision_id),
            ).fetchone()
        if existing is None:
            existing = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? AND dedupe_key = ?",
                (meeting_id, candidate_key),
            ).fetchone()
        if expected_version is not None and (
            existing is None or int(existing["version"]) != int(expected_version)
        ):
            raise RuntimeError("agent work item version conflict")

        evidence_specs: list[dict[str, Any]] = []
        seen_evidence: set[tuple[str, int, str]] = set()

        def add_evidence(raw_ids: Any, *, relation: str, quote: Any) -> None:
            if relation not in AGENT_WORK_ITEM_EVIDENCE_RELATIONS:
                raise IntelligenceProjectionError("unsupported agent work item evidence relation")
            ids = raw_ids if isinstance(raw_ids, list) else []
            if not ids and fallback_segment_id:
                ids = [fallback_segment_id]
            for raw_id in ids[:16]:
                segment_id = str(raw_id or "").strip()
                if not segment_id:
                    continue
                segment = self._conn.execute(
                    "SELECT segment_id, revision, text, normalized_text FROM transcript_segments "
                    "WHERE meeting_id = ? AND segment_id = ?",
                    (meeting_id, segment_id),
                ).fetchone()
                if segment is None:
                    raise IntelligenceProjectionError(
                        f"agent work item evidence is outside the meeting: {segment_id}"
                    )
                normalized_quote = " ".join(str(quote or "").split())[:4_000]
                if not normalized_quote:
                    normalized_quote = " ".join(
                        str(segment["normalized_text"] or segment["text"] or "").split()
                    )[:4_000]
                key = (segment_id, int(segment["revision"]), relation)
                if key in seen_evidence:
                    continue
                seen_evidence.add(key)
                evidence_specs.append(
                    {
                        "segment_id": segment_id,
                        "revision": int(segment["revision"]),
                        "relation": relation,
                        "quote": normalized_quote,
                    }
                )

        intervention_ids = intervention.get("evidence_segment_ids") if isinstance(intervention, Mapping) else None
        intervention_quote = (
            intervention.get("evidence_quote") if isinstance(intervention, Mapping) else None
        )
        if intervention_ids:
            add_evidence(intervention_ids, relation="supporting", quote=intervention_quote)
        for candidate in candidates:
            add_evidence(
                candidate.get("evidence_segment_ids"),
                relation="trigger",
                quote=intervention_quote or candidate.get("reason"),
            )
        if not evidence_specs:
            add_evidence([], relation="trigger", quote=intervention_quote)
        evidence_ids = list(dict.fromkeys(item["segment_id"] for item in evidence_specs))

        status = str(decision.get("status") or "").strip().lower()
        resolution = lifecycle_refresh and bool(previous_decision_id)
        if resolution:
            state = "resolved"
        elif isinstance(intervention, Mapping) and status == "intervention":
            state = "ready"
        elif status in {"timed_out", "failed", "protected_silent"}:
            state = "waiting_for_evidence"
        else:
            state = "investigating"
        if existing is not None and str(existing["state"]) in {"dismissed", "expired"} and not resolution:
            state = str(existing["state"])

        title = ""
        summary = ""
        if isinstance(intervention, Mapping):
            title = str(intervention.get("title") or intervention.get("event_type") or "").strip()
            summary = str(
                intervention.get("why_now") or intervention.get("reason") or intervention.get("recommendation") or ""
            ).strip()
        if not title and candidates:
            title = str(candidates[0].get("event_type") or candidates[0].get("candidate_key") or "未闭环事项")
        if not summary:
            summary = str(decision.get("decision_reason") or decision.get("status_reason") or "").strip()
        title = title[:200] or "未闭环事项"
        summary = summary[:4_000] or title
        trigger_type = str(decision.get("trigger_type") or "").strip()
        if not trigger_type and candidates:
            trigger_type = str(candidates[0].get("trigger_type") or "").strip()
        trigger_type = trigger_type or "delta"
        priority = 0
        for candidate in candidates:
            try:
                priority = max(priority, int(candidate.get("candidate_priority") or 0))
            except (TypeError, ValueError, OverflowError):
                continue
        needed_raw = decision.get("needed") or decision.get("needed_fields")
        if needed_raw is None and isinstance(intervention, Mapping):
            needed_raw = intervention.get("needed") or intervention.get("needed_fields")
        needed = [str(item).strip()[:200] for item in (needed_raw if isinstance(needed_raw, list) else []) if str(item).strip()][:32]
        valid_until = _timing_ms(
            (intervention or {}).get("valid_until_ms") if isinstance(intervention, Mapping) else decision.get("valid_until_ms")
        )
        execution_status = (
            "resolved"
            if resolution
            else "succeeded"
            if isinstance(intervention, Mapping) and status == "intervention"
            else "failed"
            if decision.get("fallback_error_code") or status in {"timed_out", "failed"}
            else status or "unknown"
        )
        failure_reason = None if execution_status in {"succeeded", "resolved"} else str(
            decision.get("fallback_error_code") or decision.get("status_reason") or ""
        ).strip() or None
        work_item_id = str(existing["work_item_id"]) if existing is not None else _stable_id(
            "work-item", meeting_id, candidate_key
        )
        version = int(existing["version"]) + 1 if existing is not None else 1
        resolved_at_ms = now_ms if resolution else (None if state != "resolved" else existing["resolved_at_ms"] if existing else now_ms)
        values = (
            candidate_key,
            state,
            priority,
            title,
            summary,
            trigger_type,
            job_id,
            decision_id,
            str(decision.get("run_id") or "").strip() or None,
            _json_dump(evidence_specs),
            _json_dump(evidence_ids),
            _json_dump(needed),
            current_seq,
            valid_until,
            execution_status,
            failure_reason,
            version,
            now_ms,
            now_ms,
            resolved_at_ms,
        )
        if existing is None:
            self._conn.execute(
                "INSERT INTO agent_work_items (work_item_id, meeting_id, dedupe_key, kind, state, priority, "
                "title, summary, trigger_type, trigger_job_id, latest_decision_id, latest_run_id, evidence_json, "
                "evidence_segment_ids_json, needed_json, last_checked_seq, next_check_at_ms, last_execution_status, "
                "failure_reason, version, created_at_ms, updated_at_ms, resolved_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (work_item_id, meeting_id, candidate_key, "commitment", *values[1:]),
            )
        else:
            self._conn.execute(
                "UPDATE agent_work_items SET dedupe_key = ?, state = ?, priority = ?, title = ?, summary = ?, "
                "trigger_type = ?, trigger_job_id = ?, latest_decision_id = ?, latest_run_id = ?, evidence_json = ?, "
                "evidence_segment_ids_json = ?, needed_json = ?, last_checked_seq = ?, next_check_at_ms = ?, "
                "last_execution_status = ?, failure_reason = ?, version = ?, updated_at_ms = ?, resolved_at_ms = ? "
                "WHERE work_item_id = ? AND meeting_id = ?",
                (*values[:17], values[18], values[19], work_item_id, meeting_id),
            )
        for evidence in evidence_specs:
            self._conn.execute(
                "INSERT OR IGNORE INTO agent_work_item_evidence (work_item_id, meeting_id, segment_id, revision, relation, quote, observed_at_ms) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    work_item_id,
                    meeting_id,
                    evidence["segment_id"],
                    evidence["revision"],
                    evidence["relation"],
                    evidence["quote"],
                    now_ms,
                ),
            )
        row = self._conn.execute(
            "SELECT * FROM agent_work_items WHERE work_item_id = ? AND meeting_id = ?",
            (work_item_id, meeting_id),
        ).fetchone()
        evidence_rows = self._conn.execute(
            "SELECT * FROM agent_work_item_evidence WHERE work_item_id = ? ORDER BY observed_at_ms, segment_id, revision",
            (work_item_id,),
        ).fetchall()
        return self._agent_work_item_dict(row, evidence_rows=evidence_rows)

    def list_agent_work_items(
        self,
        meeting_id: str,
        *,
        state: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        normalized_state = str(state or "").strip() or None
        if normalized_state is not None and normalized_state not in AGENT_WORK_ITEM_STATES:
            raise ValueError("unsupported agent work item state")
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            clauses = ["meeting_id = ?"]
            parameters: list[Any] = [meeting_id]
            if normalized_state is not None:
                clauses.append("state = ?")
                parameters.append(normalized_state)
            if kind is not None:
                if kind not in {"commitment", "discussion"}:
                    raise ValueError("unsupported agent work item kind")
                clauses.append("kind = ?")
                parameters.append(kind)
            parameters.append(limit)
            rows = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE " + " AND ".join(clauses) +
                " ORDER BY CASE state WHEN 'ready' THEN 0 WHEN 'waiting_for_evidence' THEN 1 ELSE 2 END, priority DESC, updated_at_ms DESC LIMIT ?",
                parameters,
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                evidence_rows = self._conn.execute(
                    "SELECT * FROM agent_work_item_evidence WHERE work_item_id = ? ORDER BY observed_at_ms, segment_id, revision",
                    (row["work_item_id"],),
                ).fetchall()
                result.append(self._agent_work_item_dict(row, evidence_rows=evidence_rows))
            return result

    def get_agent_work_item(self, meeting_id: str, work_item_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        work_item_id = _required(work_item_id, "work_item_id")
        with self._lock:
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? AND work_item_id = ?",
                (meeting_id, work_item_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"agent work item not found: {work_item_id}")
            evidence_rows = self._conn.execute(
                "SELECT * FROM agent_work_item_evidence WHERE work_item_id = ? ORDER BY observed_at_ms, segment_id, revision",
                (work_item_id,),
            ).fetchall()
            return self._agent_work_item_dict(row, evidence_rows=evidence_rows)

    def update_agent_work_item_state(
        self,
        *,
        meeting_id: str,
        work_item_id: str,
        state: str,
        now_ms: int,
        expected_version: int | None = None,
        failure_reason: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        work_item_id = _required(work_item_id, "work_item_id")
        state = _required(state, "state")
        if state not in AGENT_WORK_ITEM_STATES:
            raise ValueError("unsupported agent work item state")
        now_ms = max(0, int(now_ms))
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            row = self._conn.execute(
                "SELECT * FROM agent_work_items WHERE meeting_id = ? AND work_item_id = ?",
                (meeting_id, work_item_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"agent work item not found: {work_item_id}")
            if row["kind"] == "discussion":
                raise ValueError("discussion state must use the versioned discussion update")
            if expected_version is not None and int(row["version"]) != int(expected_version):
                raise RuntimeError("agent work item version conflict")
            resolved_at_ms = now_ms if state == "resolved" else None
            self._conn.execute(
                "UPDATE agent_work_items SET state = ?, version = version + 1, failure_reason = ?, "
                "resolved_at_ms = ?, updated_at_ms = ? WHERE meeting_id = ? AND work_item_id = ?",
                (state, failure_reason, resolved_at_ms, now_ms, meeting_id, work_item_id),
            )
        return self.get_agent_work_item(meeting_id, work_item_id)

    def list_jobs(
        self,
        *,
        meeting_id: str | None = None,
        lane: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if meeting_id is not None:
            clauses.append("meeting_id = ?")
            parameters.append(_required(meeting_id, "meeting_id"))
        if lane is not None:
            clauses.append("kind = ?")
            parameters.append(_required(lane, "lane"))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM jobs" + where + " ORDER BY input_transcript_seq, priority DESC, created_at_ms, "
                "CASE WHEN kind IN ('minutes','approach','index') THEN rowid END, id",
                parameters,
            ).fetchall()
        return [self._job_dict(row) for row in rows]

    def reconcile_terminal_correction_batch(
        self,
        *,
        meeting_id: str,
        batch_id: str,
        error_class: str,
        expected_evidence_hashes: Mapping[str, str],
        completed_at_ms: int,
        causation_job_id: str,
        expected_lease_owner: str | None,
        now_ms: int,
    ) -> dict[str, Any]:
        """Settle exact failed batch evidence, without charging other jobs an attempt.

        A correction batch can contain later finals than its durable job anchor.
        Only frozen original hashes can settle those targets. The current worker
        retains its lease so the executor still owns its terminal transition.
        """
        meeting_id = _required(meeting_id, "meeting_id")
        batch_id = _required(batch_id, "batch_id")
        causation_job_id = _required(causation_job_id, "causation_job_id")
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", batch_id):
            raise ValueError("unsafe correction batch id")
        if error_class not in {
            "provider_timeout", "provider_transport", "provider_502",
            "realtime_correction_provider_failed",
            "correction_usage_record_failed", "correction_terminology_changed_after_response",
            "correction_post_response_failed",
        }:
            raise ValueError("unsupported terminal correction provider failure")
        completed_at_ms = max(0, int(completed_at_ms))
        now_ms = max(0, int(now_ms))
        hashes = {str(segment_id): str(evidence_hash)
                  for segment_id, evidence_hash in expected_evidence_hashes.items()
                  if re.fullmatch(r"[0-9a-f]{64}", str(evidence_hash))}
        result = {
            "segment_ids": [], "settled_job_count": 0, "batch_id": batch_id,
            "error_class": error_class, "failure_provenance": "shared_correction_batch",
        }
        if not hashes:
            return result
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            current = self._conn.execute(
                "SELECT * FROM jobs WHERE id = ? AND meeting_id = ? AND kind = 'correction'",
                (causation_job_id, meeting_id),
            ).fetchone()
            if (current is None or int(current["created_at_ms"]) > completed_at_ms
                or completed_at_ms > now_ms):
                return result
            if expected_lease_owner:
                if (current["status"] != "running"
                    or current["lease_owner"] != expected_lease_owner
                    or int(current["lease_until_ms"] or 0) <= now_ms):
                    return result
            elif current["status"] not in {"pending", "retry_wait"}:
                # Retain the established direct pending-handler test seam;
                # unowned callers can never seize a running or cancelled task.
                return result
            for segment_id, evidence_hash in hashes.items():
                row = self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? AND segment_id = ? "
                    "AND revision = 1 AND evidence_hash = ? "
                    "AND correction_status IN ('pending','processing','failed_preserved_original')",
                    (meeting_id, segment_id, evidence_hash),
                ).fetchone()
                if row is None:
                    continue
                newer_repair = self._conn.execute(
                    "SELECT 1 FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
                    "AND evidence_segment_id = ? AND id != ? "
                    "AND status IN ('pending','retry_wait','running') AND created_at_ms > ? LIMIT 1",
                    (meeting_id, segment_id, causation_job_id, completed_at_ms),
                ).fetchone()
                if newer_repair is not None:
                    continue
                self._conn.execute(
                    "UPDATE transcript_segments SET correction_status = 'failed_preserved_original', "
                    "correction_error_class = ?, correction_updated_at_ms = ? "
                    "WHERE meeting_id = ? AND segment_id = ? AND revision = 1 AND evidence_hash = ?",
                    (error_class, now_ms, meeting_id, segment_id, evidence_hash),
                )
                result["segment_ids"].append(segment_id)
                shared_output = {
                    "schema_version": "v2_correction_shared_batch_failure.v1",
                    "called": False, "provider_attempt_count": 0,
                    "failure_provenance": "shared_correction_batch",
                    "batch_id": batch_id, "error_class": error_class,
                    "segment_id": segment_id, "evidence_hash": evidence_hash,
                    "source_completed_at_ms": completed_at_ms, "usage_known": False,
                }
                settled = self._conn.execute(
                    "UPDATE jobs SET status = 'failed', error_class = ?, output_json = ?, "
                    "completed_at_ms = ?, updated_at_ms = ?, lease_owner = NULL, lease_until_ms = NULL "
                    "WHERE meeting_id = ? AND kind = 'correction' AND id != ? "
                    "AND evidence_segment_id = ? AND evidence_hash = ? "
                    "AND status IN ('pending','retry_wait') AND created_at_ms <= ?",
                    (error_class, _json_dump(shared_output), now_ms, now_ms,
                     meeting_id, causation_job_id, segment_id, evidence_hash, completed_at_ms),
                )
                result["settled_job_count"] += int(settled.rowcount)
        result["segment_ids"].sort()
        return result

    def supersede_correction_jobs(
        self,
        *,
        meeting_id: str,
        segment_ids: list[str],
        except_job_id: str,
        now_ms: int,
    ) -> int:
        meeting_id = _required(meeting_id, "meeting_id")
        except_job_id = _required(except_job_id, "except_job_id")
        normalized_segment_ids = sorted(
            {_required(segment_id, "segment_id") for segment_id in segment_ids if str(segment_id or "").strip()}
        )
        if not normalized_segment_ids:
            return 0
        placeholders = ",".join("?" for _ in normalized_segment_ids)
        completed_at_ms = max(0, int(now_ms))
        with self._write_transaction():
            result = self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', lease_owner = NULL, "
                "lease_until_ms = NULL, error_class = 'evidence_superseded', "
                "completed_at_ms = COALESCE(completed_at_ms, ?), updated_at_ms = ? "
                "WHERE meeting_id = ? AND kind = 'correction' AND id != ? "
                f"AND evidence_segment_id IN ({placeholders}) "
                "AND status IN ('pending', 'running', 'retry_wait', 'succeeded', 'failed')",
                (
                    completed_at_ms,
                    completed_at_ms,
                    meeting_id,
                    except_job_id,
                    *normalized_segment_ids,
                ),
            )
        return int(result.rowcount)

    def mark_correction_segments_no_change(
        self,
        *,
        meeting_id: str,
        segment_ids: list[str],
        max_input_transcript_seq: int,
        now_ms: int,
        expected_evidence_hashes: Mapping[str, str] | None = None,
    ) -> list[str]:
        """Commit unchanged correction results without overwriting newer revisions."""

        meeting_id = _required(meeting_id, "meeting_id")
        normalized_segment_ids = sorted(
            {
                _required(segment_id, "segment_id")
                for segment_id in segment_ids
                if str(segment_id or "").strip()
            }
        )
        if not normalized_segment_ids:
            return []
        placeholders = ",".join("?" for _ in normalized_segment_ids)
        updated_at_ms = max(0, int(now_ms))
        max_transcript_seq = max(0, int(max_input_transcript_seq))
        with self._write_transaction():
            rows = self._conn.execute(
                "SELECT segment_id, evidence_hash FROM transcript_segments WHERE meeting_id = ? "
                f"AND segment_id IN ({placeholders}) AND transcript_seq <= ? "
                "AND revision = 1 AND correction_status IN ('pending', 'processing', 'no_change')",
                (meeting_id, *normalized_segment_ids, max_transcript_seq),
            ).fetchall()
            expected_hashes = dict(expected_evidence_hashes or {})
            committed_segment_ids = sorted(
                str(row["segment_id"]) for row in rows
                if str(row["segment_id"]) not in expected_hashes
                or str(row["evidence_hash"]) == expected_hashes[str(row["segment_id"])]
            )
            if not committed_segment_ids:
                return []
            committed_placeholders = ",".join("?" for _ in committed_segment_ids)
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'no_change', "
                "correction_before_text = normalized_text, correction_after_text = normalized_text, "
                "correction_error_class = NULL, correction_updated_at_ms = ? "
                "WHERE meeting_id = ? "
                f"AND segment_id IN ({committed_placeholders})",
                (updated_at_ms, meeting_id, *committed_segment_ids),
            )
        return committed_segment_ids

    def get_job(self, job_id: str) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"job not found: {job_id}")
        return self._job_dict(row)

    def _entity_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        entity = {
            "id": row["entity_id"],
            "text": row["text"],
            "status": row["status"],
            "evidence_segment_ids": json.loads(row["evidence_segment_ids_json"]),
            "updated_at_ms": row["updated_at_ms"],
            "version": int(row["version"]),
            "first_seen_seq": int(row["first_seen_seq"]),
            "last_updated_seq": int(row["last_updated_seq"]),
        }
        kind = str(row["kind"])
        entity.update(
            {
                "confidence": float(row["confidence"] or 0.0),
                "evidence": json.loads(row["evidence_json"] or "{}"),
            }
        )
        structured_evidence = entity["evidence"]
        document_sources = structured_evidence.get("source_evidence", []) if isinstance(structured_evidence, Mapping) else []
        if document_sources:
            with self._lock:
                state = source_evidence_state(self._conn, row["meeting_id"], document_sources)
            entity.update(source_evidence=document_sources, evidence_status=state)
            entity["source_message_id"] = structured_evidence.get("source_message_id")
            if state == "stale" and entity["status"] not in {"dismissed", "cancelled", "done", "closed", "ignored"}:
                entity["status"] = "needs_review"
        if kind == "action_item":
            entity.update({"owner": row["owner"], "deadline": row["deadline"]})
        if kind == "risk":
            entity["mitigation"] = row["mitigation"]
        return entity

    @staticmethod
    def _agent_work_item_dict(row: sqlite3.Row, evidence_rows: list[sqlite3.Row] | None = None) -> dict[str, Any]:
        """Decode the durable PI work-item projection without model internals."""

        evidence = json.loads(row["evidence_json"] or "[]")
        evidence_ids = json.loads(row["evidence_segment_ids_json"] or "[]")
        needed = json.loads(row["needed_json"] or "[]")
        item = {
            "work_item_id": row["work_item_id"],
            "meeting_id": row["meeting_id"],
            "dedupe_key": row["dedupe_key"],
            "kind": row["kind"],
            "state": row["state"],
            "priority": int(row["priority"]),
            "title": row["title"],
            "summary": row["summary"],
            "trigger_type": row["trigger_type"],
            "trigger_job_id": row["trigger_job_id"],
            "latest_decision_id": row["latest_decision_id"],
            "latest_run_id": row["latest_run_id"],
            "evidence": evidence if isinstance(evidence, list) else [],
            "evidence_segment_ids": evidence_ids if isinstance(evidence_ids, list) else [],
            "needed": needed if isinstance(needed, list) else [],
            "last_checked_seq": row["last_checked_seq"],
            "next_check_at_ms": row["next_check_at_ms"],
            "last_execution_status": row["last_execution_status"],
            "failure_reason": row["failure_reason"],
            "version": int(row["version"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "resolved_at_ms": row["resolved_at_ms"],
            "context": json.loads(row["context_json"] or "{}"),
            "input_context": json.loads(row["input_context_json"] or "{}"),
        }
        if evidence_rows is not None:
            item["evidence_links"] = [
                {
                    "segment_id": evidence_row["segment_id"],
                    "revision": int(evidence_row["revision"]),
                    "relation": evidence_row["relation"],
                    "quote": evidence_row["quote"],
                    "observed_at_ms": int(evidence_row["observed_at_ms"]),
                }
                for evidence_row in evidence_rows
            ]
        return item

    @staticmethod
    def _recording_session_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "track": row["track"],
            "track_id": row["track"],
            "source": row["track"],
            "epoch": int(row["epoch"]),
            "source_type": row["source_type"],
            "capture_generation": int(row["capture_generation"]),
            "status": row["status"],
            "sample_rate_hz": int(row["sample_rate_hz"]),
            "chunk_count": int(row["chunk_count"]),
            "sample_count": int(row["sample_count"]),
            "duration_ms": int(row["duration_ms"]),
            "file_size_bytes": int(row["file_size_bytes"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "output_relative_path": row["output_relative_path"],
            "journal_sha256": row["journal_sha256"],
            "output_sha256": row["output_sha256"],
            "output_file_size_bytes": row["output_file_size_bytes"],
            "error_class": row["error_class"],
            "started_at_ms": int(row["started_at_ms"]),
            "sealed_at_ms": row["sealed_at_ms"],
            "completed_at_ms": row["completed_at_ms"],
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _import_job_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "status": row["status"],
            "stage": row["stage"],
            "progress": int(row["progress"]),
            "source_relative_path": row["source_relative_path"],
            "original_filename": row["original_filename"],
            "file_size_bytes": int(row["file_size_bytes"]),
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "next_attempt_at_ms": int(row["next_attempt_at_ms"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "error_class": row["error_class"],
            "error_message": row["error_message"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _recording_export_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "track": row["track"],
            "track_id": row["track"],
            "epoch": int(row["epoch"]),
            "status": row["status"],
            "output_relative_path": row["output_relative_path"],
            "input_chunk_count": int(row["input_chunk_count"]),
            "input_sample_count": int(row["input_sample_count"]),
            "input_journal_sha256": row["input_journal_sha256"],
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "next_attempt_at_ms": int(row["next_attempt_at_ms"]),
            "output": json.loads(row["output_json"]) if row["output_json"] is not None else None,
            "error_class": row["error_class"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _recording_derivation_dict(row: sqlite3.Row) -> dict[str, Any]:
        meeting_id = str(row["meeting_id"])
        asset_id = str(row["asset_id"])
        return {
            "asset_id": asset_id,
            "meeting_id": meeting_id,
            "kind": row["kind"],
            "derivation": row["derivation"],
            "status": row["status"],
            "source_fingerprint": row["source_fingerprint"],
            "sources": json.loads(row["sources_json"]),
            "output_relative_path": row["output_relative_path"],
            "output_sha256": row["output_sha256"],
            "sample_rate_hz": row["sample_rate_hz"],
            "duration_ms": row["duration_ms"],
            "file_size_bytes": row["file_size_bytes"],
            "timeline_start_ms": row["timeline_start_ms"],
            "error_class": row["error_class"],
            "playback_url": (
                f"/v2/meetings/{meeting_id}/audio/mixed/{asset_id}/content" if row["status"] == "ready" else None
            ),
            "retention_policy": "local_until_user_deletes",
            "remote_upload_used": False,
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _data_governance_audit_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "event_type": row["event_type"],
            "meeting_id": row["meeting_id"],
            "deletion_job_id": row["deletion_job_id"],
            "deletion_scope": row["deletion_scope"],
            "requested_by": row["requested_by"],
            "retention_policy": row["retention_policy"],
            "occurred_at_ms": int(row["occurred_at_ms"]),
            "idempotency_key": row["idempotency_key"],
            "payload": json.loads(row["payload_json"]),
        }

    @staticmethod
    def _retention_run_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "retention_policy": row["retention_policy"],
            "status": row["status"],
            "cutoff_at_ms": int(row["cutoff_at_ms"]),
            "candidate_count": int(row["candidate_count"]),
            "deletion_job_count": int(row["deletion_job_count"]),
            "error_count": int(row["error_count"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _deletion_job_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "deletion_scope": row["deletion_scope"],
            "requested_by": row["requested_by"],
            "retention_policy": row["retention_policy"],
            "idempotency_key": row["idempotency_key"],
            "status": row["status"],
            "managed_paths": json.loads(row["paths_json"]),
            "attempts": int(row["attempts"]),
            "error_class": row["error_class"],
            "result": json.loads(row["result_json"]) if row["result_json"] is not None else None,
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _normalize_audio_chunk_source_range(
        *,
        source_sequence_start: object,
        source_sequence_end: object,
        source_timestamp_start_ms: object,
        source_timestamp_end_ms: object,
    ) -> dict[str, int | None]:
        values = {
            "source_sequence_start": source_sequence_start,
            "source_sequence_end": source_sequence_end,
            "source_timestamp_start_ms": source_timestamp_start_ms,
            "source_timestamp_end_ms": source_timestamp_end_ms,
        }
        present = {name for name, value in values.items() if value is not None}
        if not present:
            return dict.fromkeys(values)
        if len(present) != len(values):
            raise ValueError(
                "native PCM source range requires sequence and timestamp start/end values"
            )
        try:
            normalized = {name: int(value) for name, value in values.items()}
        except (TypeError, ValueError) as exc:
            raise ValueError("native PCM source range values must be integers") from exc
        if any(value < 0 for value in normalized.values()):
            raise ValueError("native PCM source range values must be non-negative")
        if normalized["source_sequence_start"] > normalized["source_sequence_end"]:
            raise ValueError("native PCM source sequence range is reversed")
        if normalized["source_timestamp_start_ms"] > normalized["source_timestamp_end_ms"]:
            raise ValueError("native PCM source timestamp range is reversed")
        return normalized

    @staticmethod
    def _audio_chunk_dict(row: sqlite3.Row) -> dict[str, Any]:
        source_range = V2Persistence._normalize_audio_chunk_source_range(
            source_sequence_start=row["source_sequence_start"],
            source_sequence_end=row["source_sequence_end"],
            source_timestamp_start_ms=row["source_timestamp_start_ms"],
            source_timestamp_end_ms=row["source_timestamp_end_ms"],
        )
        return {
            "meeting_id": row["meeting_id"],
            "track": row["track"],
            "track_id": row["track"],
            "epoch": int(row["epoch"]),
            "chunk_seq": int(row["chunk_seq"]),
            "sequence": int(row["chunk_seq"]),
            "timestamp_ms": int(row["captured_at_ms"] or row["created_at_ms"]),
            "relative_path": row["relative_path"],
            "sha256": row["sha256"],
            "sample_rate_hz": int(row["sample_rate_hz"]),
            "sample_count": int(row["sample_count"]),
            "duration_ms": int(row["duration_ms"]),
            "file_size_bytes": int(row["file_size_bytes"]),
            "status": row["status"],
            "created_at_ms": int(row["created_at_ms"]),
            **source_range,
        }

    @staticmethod
    def _meeting_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "state": row["state"],
            "title": row["title"],
            "title_source": row["title_source"],
            "started_at_ms": row["started_at_ms"],
            "ended_at_ms": row["ended_at_ms"],
            "latest_seq": int(row["latest_seq"]),
            "revision": int(row["revision"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _speaker_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "speaker_id": row["speaker_id"],
            "speaker_label": row["speaker_label"],
            "label_source": row["label_source"],
            "label_locked": bool(row["label_locked"]),
            "ordinal": int(row["ordinal"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _speaker_run_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "run_id": row["run_id"],
            "source": row["source"],
            "model": row["model"],
            "status": row["status"],
            "metadata": json.loads(row["metadata_json"] or "{}"),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _speaker_turn_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "run_id": row["run_id"],
            "turn_id": row["turn_id"],
            "start_ms": int(row["start_ms"]),
            "end_ms": int(row["end_ms"]),
            "cluster_label": row["cluster_label"],
            "speaker_id": row["speaker_id"],
            "confidence": row["confidence"],
            "is_stable": bool(row["is_stable"]),
            "window_ids": json.loads(row["window_ids_json"] or "[]"),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _speaker_attribution_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "segment_id": row["segment_id"],
            "attribution_revision": int(row["attribution_revision"]),
            "run_id": row["run_id"],
            "speaker_id": row["speaker_id"],
            "confidence": row["confidence"],
            "source": row["source"],
            "reason": row["reason"],
            "created_at_ms": int(row["created_at_ms"]),
        }

    @staticmethod
    def _semantic_paragraph_dict(
        row: sqlite3.Row,
        *,
        checkpoint_ids: list[str],
    ) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "paragraph_id": row["paragraph_id"],
            "revision": int(row["revision"]),
            "text": row["text"],
            "start_ms": row["start_ms"],
            "end_ms": row["end_ms"],
            "speaker_id": row["speaker_id"],
            "speaker_label": row["speaker_label"],
            "speaker_confidence": row["speaker_confidence"],
            "status": row["status"],
            "projection_version": int(row["projection_version"]),
            "checkpoint_ids": list(checkpoint_ids),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _segment_dict(row: sqlite3.Row) -> dict[str, Any]:
        segment = {
            "meeting_id": row["meeting_id"],
            "segment_id": row["segment_id"],
            "final_id": row["final_id"],
            "transcript_seq": int(row["transcript_seq"]),
            "text": row["text"],
            "normalized_text": row["normalized_text"],
            "started_at_ms": row["started_at_ms"],
            "ended_at_ms": row["ended_at_ms"],
            "source_track": row["source_track"],
            "duplicate_of_segment_id": row["duplicate_of_segment_id"],
            "source_duplicate_similarity": row["source_duplicate_similarity"],
            "speaker_id": row["speaker_id"],
            "speaker_label": row["speaker_label"],
            "speaker_confidence": row["speaker_confidence"],
            "speaker_attribution_revision": int(row["speaker_attribution_revision"] or 0),
            "speaker_attribution_source": row["speaker_attribution_source"],
            "speaker_attribution_reason": row["speaker_attribution_reason"],
            "revision": int(row["revision"]),
            "evidence_hash": row["evidence_hash"],
            "correction_status": row["correction_status"] or "pending",
            "correction_before_text": row["correction_before_text"],
            "correction_after_text": row["correction_after_text"],
            "correction_error_class": row["correction_error_class"],
            "correction_updated_at_ms": row["correction_updated_at_ms"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }
        if row["recovery_job_id"]:
            segment["recovery_job_id"] = row["recovery_job_id"]
            segment["recovery_provenance"] = json.loads(row["recovery_provenance_json"])
        return segment

    @staticmethod
    def _event_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "seq": int(row["seq"]),
            "event_id": row["event_id"],
            "type": row["type"],
            "aggregate_type": row["aggregate_type"],
            "aggregate_id": row["aggregate_id"],
            "occurred_at_ms": int(row["occurred_at_ms"]),
            "correlation_id": row["correlation_id"],
            "causation_id": row["causation_id"],
            "idempotency_key": row["idempotency_key"],
            "payload": json.loads(row["payload_json"]),
            "published_at_ms": row["published_at_ms"],
        }

    @staticmethod
    def _job_dict(row: sqlite3.Row) -> dict[str, Any]:
        job = {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "kind": row["kind"],
            "status": row["status"],
            "priority": int(row["priority"]),
            "input_transcript_seq": int(row["input_transcript_seq"]),
            "input_version": int(row["input_version"]),
            "evidence_segment_id": row["evidence_segment_id"],
            "evidence_hash": row["evidence_hash"],
            "generation_id": row["generation_id"],
            "trigger_type": row["trigger_type"],
            "work_item_id": row["work_item_id"],
            "trigger_reference_seq": row["trigger_reference_seq"],
            "user_request": row["user_request"],
            "request_context": json.loads(row["request_context_json"] or "{}"),
            "idempotency_key": row["idempotency_key"],
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "next_attempt_at_ms": int(row["next_attempt_at_ms"]),
            "deadline_at_ms": row["deadline_at_ms"],
            "output": json.loads(row["output_json"]) if row["output_json"] is not None else None,
            "error_class": row["error_class"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }
        if str(job["kind"]) == "intelligence":
            job.update(
                {
                    "job_created_at_ms": job["created_at_ms"],
                    "final_committed_at_ms": row["final_committed_at_ms"],
                    "job_started_at_ms": row["job_started_at_ms"],
                    "decision_completed_at_ms": row["decision_completed_at_ms"],
                    "projected_at_ms": row["projected_at_ms"],
                }
            )
            job["timing"] = _intelligence_timing_envelope(job)
        return job

    @staticmethod
    def _job_status_summary(job: dict[str, Any]) -> dict[str, Any]:
        summary = {
            "id": job["id"],
            "kind": job["kind"],
            "status": job["status"],
            "attempts": job["attempts"],
            "max_attempts": job["max_attempts"],
            "error_class": _public_job_error_class(job["error_class"]),
            "created_at_ms": job["created_at_ms"],
            "updated_at_ms": job["updated_at_ms"],
            "completed_at_ms": job["completed_at_ms"],
        }
        if str(job.get("kind") or "") == "intelligence":
            summary.update(
                {
                    "evidence_segment_id": job.get("evidence_segment_id"),
                    "deadline_at_ms": job.get("deadline_at_ms"),
                    "job_created_at_ms": job.get("job_created_at_ms", job.get("created_at_ms")),
                    "final_committed_at_ms": job.get("final_committed_at_ms"),
                    "job_started_at_ms": job.get("job_started_at_ms"),
                    "decision_completed_at_ms": job.get("decision_completed_at_ms"),
                    "projected_at_ms": job.get("projected_at_ms"),
                    "timing": job.get("timing"),
                    "trigger_type": job.get("trigger_type"),
                    "work_item_id": job.get("work_item_id"),
                    "user_request": str(job.get("user_request") or "")[:300] or None,
                    "request_context": {key: (job.get("request_context") or {})[key] for key in
                        ("profile", "intent", "topic_id", "analysis_basis_revision", "task_mode") if key in (job.get("request_context") or {})},
                }
            )
            if job.get("status") == "failed" and (job.get("request_context") or {}).get("task_mode") == "discussion_state":
                failure_output = sanitize_state_failure_output(job.get("output"))
                if failure_output is not None:
                    summary.update(failure_diagnostics=failure_output["failure_diagnostics"],
                                   provider_attempt_count=failure_output["provider_attempt_count"], usage=failure_output["usage"])
        return summary

    def _ask_message_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        evidence = json.loads(row["evidence_json"] or "[]")
        with self._lock:
            evidence_status = source_evidence_state(self._conn, row["meeting_id"], evidence)
            from .user_memory import input_context_state
            if input_context_state(self._conn, row["meeting_id"], json.loads(row["input_context_json"] or "{}")) == "stale":
                evidence_status = "stale"
        return {
            "message_id": row["message_id"],
            "thread_id": row["thread_id"],
            "meeting_id": row["meeting_id"],
            "role": row["role"],
            "content": row["content"],
            "scope": row["scope"],
            "evidence": evidence,
            "evidence_status": evidence_status,
            "status": row["status"],
            "error_class": row["error_class"],
            "pinned_kind": row["pinned_kind"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    def _note_dict(
        self,
        row: sqlite3.Row,
        *,
        evidence_rows: list[sqlite3.Row],
    ) -> dict[str, Any]:
        document_sources: list[dict[str, Any]] = []
        state = "unknown"
        if row["source_kind"] == "ask_ai" and row["source_message_id"]:
            with self._lock:
                source = self._conn.execute("SELECT evidence_json FROM ask_messages WHERE message_id=? AND meeting_id=?", (row["source_message_id"], row["meeting_id"])).fetchone()
                if source is not None:
                    original_sources = json.loads(source["evidence_json"] or "[]")
                    document_sources = [item for item in original_sources if item.get("source_type") in {"document", "meeting_attachment"}]
                    state = source_evidence_state(self._conn, row["meeting_id"], original_sources)
        return {
            "note_id": row["note_id"],
            "meeting_id": row["meeting_id"],
            "title": row["title"],
            "body": row["body"],
            "source_kind": row["source_kind"],
            "source_message_id": row["source_message_id"],
            "source_evidence": document_sources,
            "evidence_status": state,
            "version": int(row["version"]),
            "status": row["status"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "evidence": [
                {
                    "ordinal": int(evidence_row["ordinal"]),
                    "meeting_id": evidence_row["source_meeting_id"],
                    "segment_id": evidence_row["segment_id"],
                    "transcript_seq": evidence_row["transcript_seq"],
                    "start_ms": evidence_row["start_ms"],
                    "end_ms": evidence_row["end_ms"],
                    "quote": evidence_row["quote"],
                }
                for evidence_row in evidence_rows
            ],
        }

    @staticmethod
    def _suggestion_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "suggestion_id": row["suggestion_id"],
            "meeting_id": row["meeting_id"],
            "job_id": row["job_id"],
            "generation_id": row["generation_id"],
            "kind": row["kind"],
            "question_text": row["question_text"],
            "evidence_segment_id": row["evidence_segment_id"],
            "evidence_transcript_seq": int(row["evidence_transcript_seq"]),
            "evidence_hash": row["evidence_hash"],
            "state_revision": int(row["state_revision"]),
            "context_evidence": json.loads(row["context_evidence_json"] or "[]"),
            "source_evidence": json.loads(row["source_evidence_json"] or "[]"),
            "input_context": json.loads(row["input_context_json"] or "{}"),
            "supersedes_suggestion_id": row["supersedes_suggestion_id"],
            "status": row["status"],
            "draft_text": row["draft_text"],
            "draft_seq": int(row["draft_seq"]),
            "text": row["text"],
            "final_draft_seq": row["final_draft_seq"],
            "runtime": row["runtime"],
            "provider": row["provider"],
            "model": row["model"],
            "ttft_ms": row["ttft_ms"],
            "completed_ms": row["completed_ms"],
            "error_class": row["error_class"],
            "feedback": row["feedback"],
            "feedback_at_ms": row["feedback_at_ms"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "committed_at_ms": row["committed_at_ms"],
        }
