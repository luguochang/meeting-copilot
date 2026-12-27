from __future__ import annotations

import re
from datetime import timedelta, timezone
from pathlib import Path

from meeting_copilot_web_mvp import asr_refiner, provider_config_runtime, runtime_paths
from meeting_copilot_web_mvp.logging_config import get_logger

_log = get_logger("meeting_copilot_web_mvp.app")
# Pi candidates are already gated and an authoritative FunASR final is the
# endpoint boundary, so do not spend any of the 2.5s usefulness window waiting
# by default. Direct callers and legacy jobs retain the persistence default of
# 750ms; this Pi-only override remains configurable for controlled experiments.
REALTIME_INTELLIGENCE_DEBOUNCE_DEFAULT_MS = 0
REALTIME_PROVIDER_CIRCUIT_SCOPES = (
    "pi_realtime",
    "pi_deep",
    "direct_semantic",
)
REALTIME_COACH_PROJECTION_RESERVE_MS = 750
REALTIME_COACH_MIN_PROVIDER_BUDGET_MS = 1_000
# The ten-second intelligence deadline remains the hard safety barrier. This
# shorter product cutoff controls when a realtime coach result is still useful
# enough to show in the live meeting UI.
REALTIME_COACH_SOFT_CUTOFF_MS = provider_config_runtime.REALTIME_READY_CUTOFF_MS
# Keep a small local reserve for cancellation, validation, and the durable
# event projection after the soft cutoff timer fires.
REALTIME_COACH_SOFT_PROJECTION_RESERVE_MS = 250
# Keep a crashed Pi attempt visible to a restarted worker long enough for the
# provider request and durable projection to settle, but never indefinitely.
REALTIME_COACH_RESERVATION_TTL_MS = 30_000
# Descriptive alias used by reports and external probes.
REALTIME_COACH_SOFT_DELIVERY_CUTOFF_MS = REALTIME_COACH_SOFT_CUTOFF_MS
# Correction has its own cancellable transport and Provider lane. Keep its
# deadline short so stale transcript cleanup cannot accumulate or waste cost.
# Correction runs asynchronously after the authoritative final and is not on
# the coach delivery path.  The acceptance gateway's first token can take
# several seconds, so a four-second cap preserved raw ASR text even when the
# same Provider was healthy. Keep this bounded, but allow a complete short
# correction turn to finish.
# Transcript correction is an independent background lane. Large forced
# backfills can contain close to 2,000 transcript characters plus stable
# segment markers, so they need a wider Provider budget than Fast Answer or
# Pi. This does not delay partial/final ASR projection or occupy their locks.
REALTIME_CORRECTION_PROVIDER_TIMEOUT_SECONDS = 30.0
# Avoid tight durable-queue polling when the correction lane itself is full.
REALTIME_CORRECTION_LANE_RETRY_MS = 750
# A live Pi job owns the short realtime window. Correction must yield before
# starting a Provider request, then retry without consuming its attempt budget.
REALTIME_CORRECTION_PRIORITY_RETRY_MS = 250
# Continuous speech can otherwise create an unbroken chain of Answer/Pi jobs
# and starve canonical-transcript correction forever. Protect the complete
# Fast Answer delivery window, then let the independent correction lane run.
REALTIME_CORRECTION_MAX_PRIORITY_WAIT_MS = 12_000
# A candidate Pi intervention is the user-visible realtime contract. Keep
# semantic extraction off that critical path; it can be retried or produced by
# the post-meeting lane without making a valid coach card miss its deadline.
REALTIME_COACH_PI_PRIORITY_SEMANTIC_STATUS = "deferred_for_pi_priority"
# Each workload owns its Provider availability state. A short realtime Pi turn
# must not suppress a user-requested deep analysis before that lane has tried.
REALTIME_PROVIDER_AVAILABILITY_POLICY_VERSION = "scoped_realtime_provider.v2"
FRONTEND_V2_DIST_DIR = Path(__file__).resolve().parents[3] / "frontend_v2" / "dist"
SOURCE_REPO_ROOT = runtime_paths.SOURCE_REPO_ROOT
REPO_ROOT = SOURCE_REPO_ROOT
DEFAULT_RUNTIME_DATA_DIR = runtime_paths.DEFAULT_RUNTIME_DATA_DIR
LOCAL_ASR_EVENTS_APPROVED_ROOT = "artifacts/tmp/asr_events"
LOCAL_ASR_EVENTS_FORBIDDEN_PATH_LABELS = (
    ("configs/local", ("configs", "local")),
    ("data/asr_eval/local_samples", ("data", "asr_eval", "local_samples")),
    ("data/asr_eval/samples", ("data", "asr_eval", "samples")),
    ("data/local_runtime", ("data", "local_runtime")),
    ("outputs", ("outputs",)),
)
LOCAL_ASR_EVENT_TYPES = ("partial", "final", "revision", "error", "end_of_stream")
LOCAL_ASR_LIVE_EVENT_TYPES = (
    "transcript_partial",
    "transcript_final",
    "transcript_revision",
    "state_event",
    "scheduler_event",
    "suggestion_candidate_event",
    "llm_request_draft_event",
    "provider_error",
    "evaluation_summary",
    "suggestion_card",
)
LOCAL_ASR_FILE_SAFETY_FLAGS = {
    "safe_to_call_llm_now": False,
    "safe_to_call_remote_asr_now": False,
    "safe_to_read_user_audio_now": False,
    "safe_to_read_configs_local_now": False,
    "safe_to_capture_microphone_now": False,
    "safe_to_download_models_now": False,
}
OPENAI_REQUEST_BODY_REDACTION_POLICY = "local_sensitive_draft_value_guard.v1"
OPENAI_REQUEST_BODY_REDACTION_PLACEHOLDER = "[redacted:sensitive_draft_value]"
OPENAI_REQUEST_BODY_RELAY_DOMAIN_MARKER = "codexai" + ".club"
DETERMINISTIC_DEMO_DERIVATION_MODE = "deterministic_demo"
DETERMINISTIC_DEMO_PROVIDER = "deterministic_demo"
DETERMINISTIC_DEMO_MODEL = "meeting-copilot-no-cost-demo"
DETERMINISTIC_DEMO_PROMPT_VERSION = "packaged-same-chain-demo.v1"
ASR_SEMANTIC_QUALITY_FORMAL_INPUT_SOURCES = frozenset(
    {
        "real_mic",
        "browser_live_mic",
        "uploaded_file",
        "simulated_realtime_wav",
        "real_mic_recorded_wav",
    }
)
LLM_EXECUTION_CANDIDATE_SELECTION_POLICY_VERSION = "llm-execution-candidate-selection.v1"
LLM_EXECUTION_DEFAULT_MAX_CANDIDATES_PER_RUN = 5
LLM_EXECUTION_HARD_MAX_CANDIDATES_PER_RUN = 20
LLM_EXECUTION_GAP_RULE_PRIORITY = {
    "release.rollback.owner.required": 0,
    "risk.rollback.validation": 1,
    "action.owner.deadline.confirmation": 2,
    "open.question.followup": 3,
}
FORMAL_REALTIME_AI_EVENT_TYPES = frozenset(
    {
        "meeting.topic.updated",
        "meeting.open_question.updated",
        "meeting.decision.updated",
        "meeting.action_item.updated",
        "meeting.risk.updated",
        "meeting.intelligence.applied",
        "suggestion.draft.started",
        "suggestion.draft.delta",
        "suggestion.committed",
        "suggestion.superseded",
        "suggestion.evidence.remapped",
    }
)
FORMAL_REALTIME_AI_PROJECTION_KEYS = {
    "meeting.open_question.updated": "question",
    "meeting.decision.updated": "decision",
    "meeting.action_item.updated": "action_item",
    "meeting.risk.updated": "risk",
}
LOCAL_REFLEX_COACH_EVENT_TYPES = {
    "missing_next_step": "execution_gap",
    "communication_clarity": "communication_clarity",
    "strong_objection": "discovery_gap",
    "pending_question": "question_to_user",
}
V2_MEETING_TITLE_MAX_LENGTH = 200
V2_MEETING_TITLE_FORBIDDEN_PATTERN = re.compile(r"[\x00-\x1f\x7f/\\]")
V2_EXPORT_FILENAME_UNSAFE_PATTERN = re.compile(r"[\x00-\x1f\x7f<>:\"/\\|?*]+")
V2_EXPORT_FILENAME_SEPARATOR_PATTERN = re.compile(r"[\s._-]+")
V2_EXPORT_TIMEZONE = timezone(timedelta(hours=8))
OPENAI_REQUEST_BODY_SENSITIVE_PATTERN = re.compile(
    r"sk-[A-Za-z0-9_-]{8,}|"
    r"Bearer\s+\S+|"
    r"Authorization\s*:|"
    r"raw_config|"
    r"api_key|"
    r"base_url|"
    r"config_path|"
    r"configs/local",
    re.IGNORECASE,
)
SCHEMA_VALIDATION_REQUIRED_FIELDS = [
    "id",
    "type",
    "evidence_span_ids",
    "state_refs",
    "state_event_ids",
    "gap_rule_id",
    "trigger_reason",
    "trigger_source",
    "final_segment_at_ms",
    "state_event_at_ms",
    "card_created_at_ms",
    "latency_ms",
    "prompt_version",
    "model",
    "usage",
    "schema_result",
    "show_or_silence_decision",
    "segment_batch",
    "status",
]
SCHEMA_VALIDATION_OPTIONAL_FIELDS = [
    "title",
    "suggested_question",
]
SCHEMA_VALIDATION_VALID_SCHEMA_RESULTS = {"valid", "failed", "timeout", "invalid"}
SCHEMA_VALIDATION_BLOCKING_SCHEMA_RESULTS = {"failed", "timeout", "invalid"}
SCHEMA_VALIDATION_NON_STRONG_DECISIONS = {
    "silence",
    "too_late",
    "after_meeting_pending",
    "draft",
    "degraded",
}
CORRECTION_BLOCKED_BY_ASR_QUALITY = "correction_blocked_by_asr_quality"
DEGRADED_ASR_SESSION = "degraded_asr_session"
_REALTIME_CORRECTION_ASR_BLOCKERS = frozenset(
    {
        "asr_semantic_quality_blocked",
        "degraded_asr_session",
        "asr_fallback_used",
        "asr_provider_not_real",
        "asr_final_missing",
        "asr_transcript_empty",
        "mock_or_demo_session",
        "local_event_file_not_real_input",
    }
)
SCHEMA_VALIDATION_NON_STRONG_STATUSES = {
    "dismissed",
    "marked_wrong",
    "too_late",
    "too_intrusive",
}
V2_END_ASR_FINALIZATION_TIMEOUT_S = 15.0
V2_END_ASR_FINALIZATION_POLL_S = 0.05
CARD_CREATION_POLICY_CHECK_COUNT = 13
CARD_CREATION_POLICY_REALTIME_WINDOW_MS = 30_000
CARD_LIFECYCLE_PREVIEW_CHECK_COUNT = 5
# ``online_only`` is an intentional resource policy: the realtime recognizer's
# authoritative final is persisted without starting the offline refiner. Keep
# the reason in the audit record, but do not turn it into a safety blocker.
# Other degradation reasons continue to fail closed for acceptance and LLM use.
_NON_BLOCKING_ASR_RESOURCE_POLICY_REASONS = {
    asr_refiner.ONLINE_ONLY_REFINEMENT_REASON,
    asr_refiner.RESOURCE_GUARD_ONLINE_FINAL_REASON,
}
_RECOVERABLE_TRANSCRIPT_DEGRADATION_REASONS = {
    "stream_interrupted",
    "offline_refinement_unavailable",
    "offline_refinement_text_too_short",
    # In a dual-track meeting one participant lane may be intentionally silent.
    # Keep that diagnosis, but do not let it poison valid finals from the other
    # lane or block correction and post-meeting derivations.
    "asr_no_final",
    # A resident worker can still produce an authoritative offline final when
    # its online boundary ACK arrives late. Once that final is persisted,
    # correction and post-meeting derivations can safely use the evidence.
    "funasr_boundary_ack_timeout",
}
