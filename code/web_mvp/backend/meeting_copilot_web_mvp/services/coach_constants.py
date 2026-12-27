from __future__ import annotations

COACH_HISTORY_LIMIT = 12
COACH_INTERVENTION_VALIDITY_MS = 90_000
COACH_CANDIDATE_COOLDOWN_MS = 30_000
COACH_EPISODE_CONTIGUOUS_GAP_MS = 8_000
RECENT_CONTEXT_HISTORY_LIMIT = 10
_COACH_CANDIDATE_PRIORITIES = {
    "question_pending": 100,
    "commitment_without_condition": 95,
    "objection_detected": 90,
    "goal_at_risk": 85,
    "missing_next_step": 80,
    "topic_drift": 75,
    "repetition": 70,
    "monologue_duration": 65,
}
_COACH_EPISODE_DESCRIPTOR_KEYS = (
    "episode_id",
    "episode_anchor_id",
    "episode_source_track",
    "episode_speaker",
    "episode_speaker_key",
    "episode_anchor_start_ms",
    "episode_anchor_end_ms",
    "episode_latest_start_ms",
    "episode_latest_end_ms",
)
_COACH_EPISODE_DESCRIPTOR_TIME_KEYS = (
    "episode_anchor_start_ms",
    "episode_anchor_end_ms",
    "episode_latest_start_ms",
    "episode_latest_end_ms",
)
# Metrics are deliberately copied through a small allow-list before they are
# placed in the durable coach decision. This keeps queue/latency evidence
# replayable without ever promoting prompt text, provider responses, or other
# transport details into the public meeting event.
_PUBLIC_COACH_METRIC_NUMBERS = frozenset(
    {
        "elapsed_ms",
        "decision_latency_ms",
        "ttft_ms",
        "turns",
        "tool_calls",
        "context_reads",
        "checklist_reviews",
        "history_searches",
        "history_results",
        "decision_latency_budget_ms",
        "decision_timeout_ms",
        "prompt_characters",
        "system_prompt_characters",
        "tool_schema_characters",
        "request_characters",
        "session_message_count_before",
        "sidecar_queue_ms",
        "bridge_startup_ms",
        "bridge_round_trip_ms",
        "provider_connect_ms",
        "job_queue_latency_ms",
        "job_budget_remaining_at_coach_start_ms",
        "soft_budget_remaining_at_coach_start_ms",
        "soft_provider_budget_ms",
        "soft_deadline_at_ms",
        "soft_cutoff_elapsed_ms",
        "soft_timeout_projection_at_ms",
        "late_result_completed_at_ms",
        "provider_timeout_ms",
        "provider_status_code",
        "coach_skill_version",
        "realtime_circuit_failure_count",
        "realtime_circuit_retry_after_ms",
        "realtime_circuit_identity_generation",
        "provider_attempt_count",
        "realtime_provider_reservation_attempt_generation",
    }
)
_PUBLIC_COACH_METRIC_BOOLEANS = frozenset(
    {
        "checklist_reviewed",
        "within_latency_budget",
        "session_reused",
        "bridge_process_reused",
        "correction_lane_active_at_coach_start",
        "intervention_suppressed",
        "fallback_suppressed",
        "fallback_after_provider_failure",
        "fallback_after_circuit_suppression",
        "fallback_after_response_validation",
        "provider_late_result_discarded",
        "pi_intervention",
        "realtime_circuit_half_open",
        "realtime_circuit_admitted",
        "provider_attempted",
        "deadline_budget_exhausted",
        "deadline_exceeded",
        "soft_cutoff_triggered",
        "late_result_discarded",
    }
)
_PUBLIC_COACH_METRIC_STRINGS = frozenset(
    {
        "coach_skill_id",
        "suppression_reason",
        "realtime_circuit_state",
        "realtime_circuit_reason",
        "realtime_circuit_last_failure_class",
        "provider_availability_policy",
        "provider_access_scope",
        "provider_availability_terminal",
        "provider_availability_terminal_reason",
        "semantic_branch_status",
        "semantic_branch_error_class",
        "deadline_error_code",
        "prompt_profile",
        "realtime_provider_reservation_attempt_token",
        "response_validation_category",
        "response_validation_error",
    }
)
_PUBLIC_COACH_METRIC_LISTS = frozenset(
    {
        "checklist_item_ids",
        "tool_names",
        "tool_errors",
        "available_tool_names",
    }
)
