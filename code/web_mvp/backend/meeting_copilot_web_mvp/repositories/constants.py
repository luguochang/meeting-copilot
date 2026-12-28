from __future__ import annotations

import os
import re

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
