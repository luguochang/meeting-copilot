from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.realtime_intelligence import RealtimeIntelligenceRequest
from meeting_copilot_web_mvp.streaming_llm_provider import OpenAICompatibleStreamingProvider

from .correction_audit import AutomaticCoachCorrectionDeferred


@dataclass(slots=True, init=False, repr=False, eq=False)
class _EvidenceState:
    context: list[dict[str, Any]]
    current_answer: Any
    current_answer_context_ids: Any
    document_evidence: Any
    due_source: Any
    input_binding: Any
    job_id: str
    material_context: Any
    meeting_id: str
    new_segments: list[dict[str, Any]]
    participation: bool
    participation_retrieval: list[dict[str, Any]]
    preparation: Any
    project_context: Any
    project_outcomes: Any
    request: RealtimeIntelligenceRequest
    request_metadata: dict[str, Any]
    retrieval_segments: Any
    rolling_state: dict[str, Any]
    selected_knowledge: Any
    semantic_windows: Any
    snapshot: Any
    target: Any
    target_id: str
    topic: Any
    trigger_type: str
    user_memory: Any


@dataclass(slots=True, init=False, repr=False, eq=False)
class _PolicyState:
    answer_job: Any
    applied: Any
    closure_request: Any
    coach_enabled: bool
    coach_priority_mode: str
    coach_runtime_requested: str
    now_ms: Any
    proactive_policy: Any


@dataclass(slots=True, init=False, repr=False, eq=False)
class _ReflexState:
    applied_decision: Any
    applied_intervention: Any
    candidate_payloads: Any
    intervention_payload: Any
    local_reflex_candidates: Any
    local_reflex_decision: dict[str, Any]
    local_reflex_event_context: dict[str, Any]
    local_reflex_kind: str
    local_reflex_result: Any
    local_reflex_soft_deadline_at_ms: int | None
    local_reflex_started_at_ms: int
    local_reflex_timing: Any
    projected_intervention: Any
    projection_response: dict[str, Any]
    valid_until_ms: int


@dataclass(slots=True, init=False, repr=False, eq=False)
class _ProviderState:
    coach_correction_wait: AutomaticCoachCorrectionDeferred | None
    coach_provider_attempt_count: int
    coach_runtime_failure_metrics: dict[str, Any]
    config: llm_service.LlmConfig
    job_deadline_at_ms: int | None
    pi_coach_attempt_count: int
    provider: OpenAICompatibleStreamingProvider
    provider_attempt_context: ContextVar[tuple[int, str, str] | None]
    provider_attempt_records: dict[int, dict[str, Any]]
    provider_attempt_sequence: int
    semantic_provider_attempt_count: int
    soft_deadline_at_ms: int | None
    traced_pi_runtime: Any
    traced_provider: Any


@dataclass(slots=True, init=False, repr=False, eq=False)
class _CandidatesState:
    coach_candidate_payloads: Any
    coach_candidates: Any
    coach_evaluation_started_at_ms: int
    coach_gate_open: bool
    coach_provider_timeout_ms: int
    coach_would_trigger: Any
    cooldown_suppressed_candidate_keys: tuple[str, ...]
    correction_lane_active_at_coach_start: Any
    detected_coach_candidates: Any
    eligible_coach_audit_payloads: Any
    eligible_coach_candidate_payloads: Any
    hard_budget_exhausted: bool
    hard_coach_provider_timeout_ms: Any
    job_budget_remaining_at_coach_start_ms: Any
    lifecycle_previous_decision: dict[str, Any] | None
    lifecycle_refresh: bool
    soft_budget_exhausted: bool
    soft_budget_remaining_at_coach_start_ms: Any
    soft_provider_budget_ms: Any


@dataclass(slots=True, init=False, repr=False, eq=False)
class _AdmissionState:
    circuit_outcome: Any
    coach_budget_exhausted: bool
    coach_circuit_admission: Any
    coach_circuit_permit: Any
    coach_circuit_reason: str | None
    coach_circuit_suppressed: bool
    coach_reservation: dict[str, Any] | None
    coach_reservation_audit: dict[str, Any]
    coach_reservation_conflict: dict[str, Any] | None
    coach_reservation_reason: str | None
    coach_reservation_suppressed: bool
    coach_triggered: Any
    provider_access_scope: str
    provider_circuit: Any
    realtime_circuit_identity: Any


@dataclass(slots=True, init=False, repr=False, eq=False)
class _ReservationState:
    reservation_candidate_keys: list[str]
    reservation_episode_descriptors: Any
    reservation_episode_ids: list[str]
    reservation_id: str
    reservation_now_ms: int
    reservation_priority: Any
    reservation_result: Any


@dataclass(slots=True, init=False, repr=False, eq=False)
class _ExecutionState:
    coach_outcome: Any
    coach_result: dict[str, Any]
    deadline_timeout_projected: bool
    late_result_discarded: bool
    lifecycle_silent: Any
    result: Any
    semantic_branch_error_class: str | None
    semantic_branch_status: str
    timeout_code: str


@dataclass(slots=True, init=False, repr=False, eq=False)
class _MetricsState:
    agent_metrics: dict[str, Any]
    provider_attempt_count: int
    provider_attempted: bool
    provider_availability: dict[str, Any]
    provider_circuit_snapshot: Any
    provider_terminal_reason: str
    provider_terminal_status: str
    soft_cutoff_reached_before_projection: bool


@dataclass(slots=True, init=False, repr=False, eq=False)
class _ProjectionState:
    applied_coach_decision: Any
    applied_coach_intervention: Any
    coach_decision: dict[str, Any]
    coach_intervention: Any
    coach_timing: Any
    completed_at_ms: int
    deep_answer_id: Any
    deep_revision: Any
    formal_event_context: dict[str, Any]
    pi_provider_attempted: bool
    prompt_profile: str
    public_agent_metrics: Any
    soft_cutoff_elapsed_ms: int | None
    supersedes_deep_decision_id: Any


@dataclass(frozen=True, slots=True, repr=False)
class ProviderAttemptTrace:
    """The Provider adapters retain only the evidence and attempt trace they observe."""

    job: dict[str, Any]
    meeting_id: str
    job_id: str
    provider_attempt_records: dict[int, dict[str, Any]]
    provider_attempt_context: ContextVar[tuple[int, str, str] | None]


@dataclass(slots=True, repr=False, eq=False)
class IntelligenceJobRun:
    """Mutable evidence, decisions and diagnostics for a single execution."""

    job: dict[str, Any]
    provider_lane_acquired: bool
    evidence: _EvidenceState = field(default_factory=_EvidenceState)
    policy: _PolicyState = field(default_factory=_PolicyState)
    reflex: _ReflexState = field(default_factory=_ReflexState)
    provider: _ProviderState = field(default_factory=_ProviderState)
    candidates: _CandidatesState = field(default_factory=_CandidatesState)
    admission: _AdmissionState = field(default_factory=_AdmissionState)
    reservation: _ReservationState = field(default_factory=_ReservationState)
    execution: _ExecutionState = field(default_factory=_ExecutionState)
    metrics: _MetricsState = field(default_factory=_MetricsState)
    projection: _ProjectionState = field(default_factory=_ProjectionState)
