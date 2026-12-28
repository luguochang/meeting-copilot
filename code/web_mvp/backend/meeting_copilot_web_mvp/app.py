"""FastAPI application factory and backward-compatible imports for local integrations."""
# ruff: noqa: F401  (legacy module-level imports are public patch points)
from __future__ import annotations

import asyncio
from copy import deepcopy
from contextvars import ContextVar
import hashlib
import inspect
import hmac
import json
import math
import os
import platform
import structlog
import subprocess
import threading
import time
import uuid
import httpx
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
from typing import Any, Literal, Mapping, Sequence
import unicodedata
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, HTTPException, Request, Response, UploadFile, File, Form, Query, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from meeting_copilot_web_mvp import runtime_paths
from meeting_copilot_web_mvp.logging_config import (
    ManagedRotatingLogStream,
    configure_logging,
    get_logger,
)
from meeting_copilot_web_mvp.meeting_preparation import (
    MeetingPreparationStore, normalize_correction_mode, normalize_live_analysis_profile,
)
from meeting_copilot_web_mvp.correction_capability import correction_capability
from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp import asr_refiner
from meeting_copilot_web_mvp import asr_resource_guard
from meeting_copilot_web_mvp import asr_stream
from meeting_copilot_web_mvp import batch_transcribe
from meeting_copilot_web_mvp import diagnostic_bundle
from meeting_copilot_web_mvp import provider_config_runtime
from meeting_copilot_web_mvp import capability_status
from meeting_copilot_web_mvp.provider_config_store import ProviderConfigStore
from meeting_copilot_web_mvp.data_governance import (
    DataGovernanceService,
    normalize_deletion_scope,
)
from meeting_copilot_web_mvp.docx_export import render_docx
from meeting_copilot_web_mvp import asr_correct
from meeting_copilot_web_mvp import auto_suggestion_orchestrator
from meeting_copilot_web_mvp import audio_assets
from meeting_copilot_web_mvp import correction_budget_policy
from meeting_copilot_web_mvp import desktop_parent_watchdog
from meeting_copilot_web_mvp import realtime_transcript_correction
from meeting_copilot_web_mvp.canonical_transcript import project_canonical_transcript
from meeting_copilot_web_mvp.capability_pack_manager import (
    CapabilityPackError,
    CapabilityPackManager,
)
from meeting_copilot_web_mvp.llm_lane_locks import LaneLockRegistry, ProviderLaneRegistry
from meeting_copilot_web_mvp.correction_provider_availability import (
    CorrectionProviderAvailability,
    CorrectionProviderAvailabilityDeferred,
)
from meeting_copilot_web_mvp.realtime_provider_circuit import (
    CircuitAdmission,
    RealtimeProviderCircuit,
    classify_realtime_provider_failure,
    normalize_retry_after_ms,
)
from meeting_copilot_web_mvp.pipeline_trace import (
    PipelineTraceCollector,
    classify_pipeline_failure,
    observe_provider_timing,
    ui_render_requirement,
)
from meeting_copilot_web_mvp.realtime_slo import RealtimeSLOStore
from meeting_copilot_web_mvp.coach_ui_render_receipt import current_publication_receipt, normalize_receipt
from meeting_copilot_web_mvp.application_schema import (
    bootstrap_application_schema,
    safe_schema_migration_report,
)
from meeting_copilot_web_mvp.knowledge_api import mount_knowledge_api
from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository, KnowledgeConflict, KnowledgeScopeError
from meeting_copilot_web_mvp.project_outcomes_api import mount_project_outcomes_api
from meeting_copilot_web_mvp.project_export_api import mount_project_export_api
from meeting_copilot_web_mvp.source_library_api import mount_source_library_api
from meeting_copilot_web_mvp.project_reconcile_api import mount_project_reconcile_api
from meeting_copilot_web_mvp.memory_api import mount_memory_api
from meeting_copilot_web_mvp.memory_jobs_api import mount_memory_jobs_api
from meeting_copilot_web_mvp.preparation_jobs_api import mount_preparation_jobs_api
from meeting_copilot_web_mvp.knowledge_context import format_source_evidence, retrieve_meeting_knowledge
from meeting_copilot_web_mvp.v2_persistence import (
    DEFAULT_EVENT_PAGE_LIMIT,
    IntelligenceDeadlineExceeded,
    IntelligenceEvidenceSuperseded,
    INTELLIGENCE_DEBOUNCE_MS,
    INTELLIGENCE_MAX_BATCH_SEGMENTS,
    INTELLIGENCE_REALTIME_BUDGET_MS,
    MAX_EVENT_PAGE_LIMIT,
    ReviewDocumentConflict,
    REVIEW_DOCUMENT_KINDS,
    SpeakerLabelConflict,
    MeetingDeletedError,
    StaleEvidenceError,
    V2Persistence,
    transcript_evidence_hash,
)
from meeting_copilot_web_mvp.review_export import (
    build_transcript_versions,
    export_fact_items,
    export_minutes,
    export_minutes_markdown,
    export_transcript,
    format_meeting_datetime,
    format_meeting_duration,
    transcript_display_line,
    value_text,
)
from meeting_copilot_web_mvp.v2_migration import (
    MigrationPreflightError,
    MigrationExecutionError,
    migrate_v1_to_v2,
)
from meeting_copilot_web_mvp.v2_pipeline import DurableJobExecutor, DueCoachRefreshScheduler
from meeting_copilot_web_mvp.recording_export import RecordingExportExecutor
from meeting_copilot_web_mvp.recording_recovery import (
    reconcile_and_recover_abandoned_recordings,
    reconcile_and_recover_expired_recordings,
)
from meeting_copilot_web_mvp.discussion_state_provider import NonStreamingStateProvider
from meeting_copilot_web_mvp.streaming_llm_provider import (
    OpenAICompatibleStreamingProvider,
)
from meeting_copilot_web_mvp.pi_coach_runtime import (
    PiCoachSidecar,
    configured_coach_runtime,
    pi_bridge_prewarm_enabled,
)
from meeting_copilot_web_mvp.pi_coach_pool import PiCoachRuntimePool
from meeting_copilot_web_mvp.pi_evidence_registry import PiEvidenceRegistry
from meeting_copilot_web_mvp.v2_streaming_suggestions import (
    build_realtime_suggestion_messages,
    generate_streaming_suggestion,
)
from meeting_copilot_web_mvp.realtime_answer_copilot import (
    automatic_answer_policy_gate,
    build_realtime_answer_messages,
    detect_answer_trigger,
    detect_discussion_trigger,
    ground_realtime_answer,
    is_low_information_question_tail,
)
from meeting_copilot_web_mvp.automatic_coach_policy import (
    automatic_deep_coach_admission,
    is_automatic_participation_discussion,
    is_typed_automatic_participation_discussion,
    automatic_intelligence_admission,
    automatic_discussion_admission,
    discussion_understanding_ready,
    automatic_task_due_admission,
)
from meeting_copilot_web_mvp.coach_lifecycle import (
    coach_decision_replaces_prior_intervention,
    is_deep_answer_coach_decision,
)
from meeting_copilot_web_mvp.realtime_intelligence import (
    CoachCandidateEvent,
    CoachIntervention,
    IntelligenceResponseValidationError,
    MAX_CONTEXT_PARAGRAPHS,
    MAX_NEW_PARAGRAPHS,
    MAX_RETRIEVAL_PARAGRAPHS,
    RealtimeIntelligenceRequest,
    RealtimeIntelligenceResponse,
    build_local_reflex_intervention,
    build_realtime_coach_provenance_decision,
    build_llm_first_event_context,
    realtime_intelligence_batch_id,
    realtime_coach_candidate_events,
    run_realtime_coach_routed,
    run_realtime_intelligence,
    should_run_realtime_coach,
)
from meeting_copilot_web_mvp.asr_semantic_quality import (
    BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER,
    evaluate_semantic_quality,
)
from meeting_copilot_web_mvp.transcript_normalizer import normalize as _normalize_text
from meeting_copilot_web_mvp import metrics as _metrics
from meeting_copilot_web_mvp.recording_status import recording_attempt_failed, recording_needs_assembly
from meeting_copilot_web_mvp.post_meeting_failures import permanent_post_meeting_failure, post_meeting_provider_failure
from meeting_copilot_web_mvp.discussion_state_diagnostics import state_failure_output
from meeting_copilot_web_mvp.storage_governance import (
    UnsafeManagedPathError,
    ensure_private_directory,
    harden_managed_storage_permissions,
    preflight_meeting_storage,
)
from meeting_copilot_web_mvp.local_api_auth import (
    BOOTSTRAP_PATH,
    LOCAL_API_TOKEN_ENV,
    SESSION_COOKIE_NAME,
    LocalApiAuthMiddleware,
    health_proof,
    session_cookie_value,
    token_status,
)

configure_logging()
from .services.app_constants import _log
_metrics.log_config_status()

from meeting_copilot_core.session_snapshot import build_markdown_report
from meeting_copilot_web_mvp.asr_live_events import (
    ASR_LIVE_SOURCE,
    ASR_LIVE_TRACE_KIND,
    asr_event_source_metadata,
    build_asr_live_events,
    render_asr_sse_events,
)
from meeting_copilot_web_mvp.asr_live_repository import (
    InMemoryAsrLiveSessionRepository,
)
from meeting_copilot_web_mvp.sqlite_repository import (
    InMemorySettingsUsageRepository,
    SqliteAsrLiveSessionRepository,
    SqlitePersistenceCoordinator,
    SqliteSessionRepository,
    SqliteSettingsUsageRepository,
    migrate_json_to_sqlite,
)
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller
from meeting_copilot_web_mvp.asr_live_report import (
    build_asr_live_draft_review,
    render_asr_live_draft_markdown,
)
from meeting_copilot_web_mvp.demo_evaluation import evaluate_demo_snapshot
from meeting_copilot_web_mvp.demo_fixtures import (
    list_demo_fixtures,
    session_payload_from_fixture,
)
from meeting_copilot_web_mvp.live_events import (
    build_mock_live_events,
    event_source_metadata,
    render_sse_events as render_live_sse_events,
)
from meeting_copilot_web_mvp.replay_events import build_replay_events, render_sse_events
from meeting_copilot_web_mvp.repository import (
    CardStatusTransitionError,
    InMemorySessionRepository,
    JsonFileSessionRepository,
    SESSION_ID_PATTERN,
)

from .schemas.sessions import (
    CreateAsrLiveSessionFromEventFileRequest, CreateAsrLiveSessionRequest, CreateFixtureSessionRequest,
    CreateLlmExecutionRunsRequest, CreateMacLocalShadowMvpDemoSessionRequest,
    CreateMainlineAsrBlockedTrialSessionRequest, CreateMainlineTrialFeedbackExportClosureRequest,
    CreateRealisticMeetingSimulationPackSessionRequest, CreateSessionRequest, PatchAutoSuggestionStatusRequest,
    ReviewGenerationRequest, RunRealtimeCorrectionsRequest, UpdateCardStatusRequest, _DurableCorrectionRequest,
)
from .schemas.settings import (
    AsrSettings, BudgetSettings, DesktopProviderConfigRequest, FeatureSwitchPatch, SettingsPayload,
    SuggestionSettings, WebProviderConfigRequest,
)
from .services.app_constants import (
    ASR_SEMANTIC_QUALITY_FORMAL_INPUT_SOURCES, CARD_CREATION_POLICY_CHECK_COUNT,
    CARD_CREATION_POLICY_REALTIME_WINDOW_MS, CARD_LIFECYCLE_PREVIEW_CHECK_COUNT,
    CORRECTION_BLOCKED_BY_ASR_QUALITY, DEFAULT_RUNTIME_DATA_DIR, DEGRADED_ASR_SESSION,
    DETERMINISTIC_DEMO_DERIVATION_MODE, DETERMINISTIC_DEMO_MODEL, DETERMINISTIC_DEMO_PROMPT_VERSION,
    DETERMINISTIC_DEMO_PROVIDER, FORMAL_REALTIME_AI_EVENT_TYPES, FORMAL_REALTIME_AI_PROJECTION_KEYS,
    FRONTEND_V2_DIST_DIR, LLM_EXECUTION_CANDIDATE_SELECTION_POLICY_VERSION,
    LLM_EXECUTION_DEFAULT_MAX_CANDIDATES_PER_RUN, LLM_EXECUTION_GAP_RULE_PRIORITY,
    LLM_EXECUTION_HARD_MAX_CANDIDATES_PER_RUN, LOCAL_ASR_EVENTS_APPROVED_ROOT,
    LOCAL_ASR_EVENTS_FORBIDDEN_PATH_LABELS, LOCAL_ASR_EVENT_TYPES, LOCAL_ASR_FILE_SAFETY_FLAGS,
    LOCAL_ASR_LIVE_EVENT_TYPES, LOCAL_REFLEX_COACH_EVENT_TYPES, OPENAI_REQUEST_BODY_REDACTION_PLACEHOLDER,
    OPENAI_REQUEST_BODY_REDACTION_POLICY, OPENAI_REQUEST_BODY_RELAY_DOMAIN_MARKER,
    OPENAI_REQUEST_BODY_SENSITIVE_PATTERN, REALTIME_COACH_MIN_PROVIDER_BUDGET_MS,
    REALTIME_COACH_PI_PRIORITY_SEMANTIC_STATUS, REALTIME_COACH_PROJECTION_RESERVE_MS,
    REALTIME_COACH_RESERVATION_TTL_MS, REALTIME_COACH_SOFT_CUTOFF_MS, REALTIME_COACH_SOFT_DELIVERY_CUTOFF_MS,
    REALTIME_COACH_SOFT_PROJECTION_RESERVE_MS, REALTIME_CORRECTION_LANE_RETRY_MS,
    REALTIME_CORRECTION_MAX_PRIORITY_WAIT_MS, REALTIME_CORRECTION_PRIORITY_RETRY_MS,
    REALTIME_CORRECTION_PROVIDER_TIMEOUT_SECONDS, REALTIME_INTELLIGENCE_DEBOUNCE_DEFAULT_MS,
    REALTIME_PROVIDER_AVAILABILITY_POLICY_VERSION, REALTIME_PROVIDER_CIRCUIT_SCOPES, REPO_ROOT,
    SCHEMA_VALIDATION_BLOCKING_SCHEMA_RESULTS, SCHEMA_VALIDATION_NON_STRONG_DECISIONS,
    SCHEMA_VALIDATION_NON_STRONG_STATUSES, SCHEMA_VALIDATION_OPTIONAL_FIELDS, SCHEMA_VALIDATION_REQUIRED_FIELDS,
    SCHEMA_VALIDATION_VALID_SCHEMA_RESULTS, SOURCE_REPO_ROOT, V2_END_ASR_FINALIZATION_POLL_S,
    V2_END_ASR_FINALIZATION_TIMEOUT_S, V2_EXPORT_FILENAME_SEPARATOR_PATTERN, V2_EXPORT_FILENAME_UNSAFE_PATTERN,
    V2_EXPORT_TIMEZONE, V2_MEETING_TITLE_FORBIDDEN_PATTERN, V2_MEETING_TITLE_MAX_LENGTH,
    _NON_BLOCKING_ASR_RESOURCE_POLICY_REASONS, _REALTIME_CORRECTION_ASR_BLOCKERS,
    _RECOVERABLE_TRANSCRIPT_DEGRADATION_REASONS,
)
from .services.coach_candidates import _coach_candidate_payloads, _latest_active_pi_coach_intervention
from .services.coach_capability import _coach_runtime_capability
from .services.coach_constants import (
    COACH_CANDIDATE_COOLDOWN_MS, COACH_EPISODE_CONTIGUOUS_GAP_MS, COACH_HISTORY_LIMIT,
    COACH_INTERVENTION_VALIDITY_MS, RECENT_CONTEXT_HISTORY_LIMIT, _COACH_CANDIDATE_PRIORITIES,
    _COACH_EPISODE_DESCRIPTOR_KEYS, _COACH_EPISODE_DESCRIPTOR_TIME_KEYS, _PUBLIC_COACH_METRIC_BOOLEANS,
    _PUBLIC_COACH_METRIC_LISTS, _PUBLIC_COACH_METRIC_NUMBERS, _PUBLIC_COACH_METRIC_STRINGS,
)
from .services.coach_follow_up import (
    _bounded_coach_runtime_history, _bounded_recent_context_history, _coach_due_work_items,
    _latest_formal_coach_decision, _latest_formal_coach_follow_up, _latest_formal_semantic_follow_up,
)
from .services.coach_history import (
    _bounded_formal_coach_history, _coach_follow_up_from_event_payload, _coach_supersession_index,
    _formal_projection_metadata, _normalized_history_text,
)
from .services.coach_lifecycle import (
    _coach_decision_timing_envelope, _coach_episode_descriptors_for_reservation, _partition_coach_candidates,
    _pi_lifecycle_resolution_signal,
)
from .services.coach_metrics import _public_coach_agent_metrics
from .services.correction_audit import (
    AutomaticCoachCorrectionDeferred, CorrectionBatchDeferred, CorrectionLaneCapacityDeferred,
    CorrectionProviderPriorityDeferred, CorrectionProviderTerminalDegraded, CorrectionResultRejected,
    ProviderRuntimeNotConfiguredDeferred, RealtimeCorrectionPostResponseError, RealtimeCorrectionProviderError,
    V2TranscriptRevisionConflict, _audited_terminal_correction_batch, _correction_blocker_error_code_for_blockers,
    _correction_original_evidence_hashes, _realtime_correction_blocker_error_code,
    _realtime_correction_provider_error_code, _safe_returned_correction_usage,
)
from .services.correction_projection import _commit_v2_transcript_revisions
from .services.derivation_policy import (
    _ensure_enabled_llm_allowed, _ensure_llm_provider_allowed_for_derivation,
    _has_causally_closed_unrefined_online_final, _has_recoverable_semantic_quality_failure,
    _realtime_correction_blockers, _recompute_asr_semantic_quality,
)
from .services.draft_projection import (
    _clear_ended_coach_projection, _overlay_realtime_provider_reservation, _snapshot_with_owned_asr_draft,
)
from .services.execution_previews import (
    _candidate_events_from_record, _disabled_execution_runs_from_record, _enabled_execution_candidate_limit,
    _evidence_spans_by_id_from_record, _execution_preview_candidate_id, _execution_preview_confidence,
    _execution_preview_rank, _execution_previews_from_record, _format_mmss, _live_evaluation,
    _render_evidence_context, _replay_evaluation, _request_draft_events_from_record,
    _select_enabled_execution_previews,
)
from .services.export_download import (
    _v2_complete_transcript, _v2_export_content_disposition, _v2_export_date, _v2_export_download_response,
    _v2_export_filename_component, _v2_export_problem, _v2_validate_export_download_contract,
)
from .services.export_payload import (
    _export_offset, _render_v2_export_markdown, _single_line_export_text, _v2_export_payload,
)
from .services.intelligence_input import (
    _v2_intelligence_batch_segments, _v2_intelligence_role_hint, _v2_intelligence_semantic_windows,
    _v2_intelligence_source_track,
)
from .services.live_history import (
    _asr_live_acceptance_blockers, _asr_live_event_source_metadata, _asr_live_formal_derivation_projection,
    _asr_live_input_source, _asr_live_session_hidden_from_default_history, _asr_live_session_summary,
    _asr_live_transcript_stats, _audio_media_type, _dedupe_strings, _effective_asr_degradation_reasons,
    _enabled_llm_execution_blockers, _formal_derivation_quality_blocked, _merge_records_by_id,
    _minutes_record_has_content, _persist_asr_live_record_fields, _post_meeting_asr_profile,
    _realtime_asr_providers,
)
from .services.local_event_files import (
    _display_local_asr_events_path, _forbidden_local_asr_events_path_errors_for, _is_local_asr_number,
    _is_under_local_asr_events_root, _load_local_asr_events, _local_asr_event_file_error_detail,
    _local_asr_events_read_path, _local_asr_input_event_counts, _local_asr_live_event_counts,
    _local_asr_llm_statuses, _path_has_suffix_parts, _repo_relative_path, _validate_local_asr_event_confidence,
    _validate_local_asr_event_contract, _validate_local_asr_event_timestamps, _validate_local_asr_events_path,
)
from .services.meeting_metadata import (
    _live_asr_record_is_finalized, _v2_snapshot_with_meeting_metadata, _validated_v2_meeting_title,
)
from .services.provider_policy import (
    _acquire_direct_semantic_provider_admission, _elapsed_milliseconds, _mark_provider_probe_succeeded,
    _provider_probe_result_with_readiness, _realtime_coach_budget_ms, _realtime_coach_soft_budget_ms,
    _realtime_coach_soft_deadline_at_ms, _realtime_provider_identity, _realtime_retry_after_ms,
    _valid_host_coach_source_retraction,
)
from .services.runtime_policy import (
    _coach_enabled_by_environment, _configured_intelligence_debounce_for_app, _pi_local_reflex_first_enabled,
    _positive_provider_lane_setting, _realtime_intelligence_debounce_ms, _run_coroutine_sync,
)
from .services.runtime_tasks import _cancel_active_capture_tasks, _pi_priority_intelligence_result
from .services.context import AppContext


def _register_routes(ctx: AppContext) -> None:
    # Keep direct routes on the FastAPI-owned APIRouter, in declaration order.
    # The external API modules already register their own child routers.
    router = ctx.app.router
    ctx.register_health(router)
    ctx.register_governance(router)
    ctx.register_meeting_preparation(router)
    ctx.app.state.run_project_reconcile_with_admission = ctx._run_project_reconcile_with_admission
    ctx.app.state.run_memory_reconcile_with_admission = ctx._run_memory_reconcile_with_admission
    ctx.app.state.run_preparation_with_admission = ctx._run_preparation_with_admission
    ctx.register_meetings(router)
    ctx.register_recording_import(router)
    ctx.register_meeting_reads(router)
    ctx.register_notes(router)
    ctx.register_questions(router)
    ctx.register_review(router)
    ctx.register_review_delivery(router)
    ctx.register_meeting_end(router)
    ctx.register_entities(router)
    ctx.register_meeting_events(router)
    ctx.register_meeting_audio(router)
    ctx.register_workbench(router)
    ctx.register_provider_health(router)
    ctx.register_provider_runtime(router)
    ctx.register_settings(router)
    ctx.register_live_audio(router)
    ctx.register_demo_sessions(router)
    ctx.register_sessions(router)
    ctx.register_live_events(router)
    ctx.register_live_suggestions(router)
    ctx.app.state.run_asr_live_session_realtime_corrections_once = ctx.run_asr_live_session_realtime_corrections_once
    ctx.app.state.run_asr_live_session_realtime_corrections_once_async = ctx._run_asr_live_session_realtime_corrections_async
    ctx.register_session_exports(router)
    ctx.register_session_management(router)


def create_app(
    repository: InMemorySessionRepository | JsonFileSessionRepository | SqliteSessionRepository | None = None,
    data_dir: str | Path | None = None,
    allow_fake_asr_fallback: bool = False,
    prewarm_funasr: bool = False,
    semantic_projection_mode: str = "legacy",
    frontend_dir: str | Path | None = None,
) -> FastAPI:
    ctx = AppContext(
        repository=repository,
        data_dir=data_dir,
        allow_fake_asr_fallback=allow_fake_asr_fallback,
        prewarm_funasr=prewarm_funasr,
        semantic_projection_mode=semantic_projection_mode,
        frontend_dir=frontend_dir,
    )
    ctx.configure_http()
    ctx.initialize_storage()
    ctx.initialize_capabilities()
    ctx.restore_provider()
    ctx.expose_repositories()
    ctx.mount_external_apis()
    ctx.initialize_runtime_services()
    ctx.initialize_coach_runtime()
    ctx.initialize_import_worker()
    ctx.wire_capture()
    ctx.initialize_provider_lanes()
    ctx.configure_provider_clients()
    ctx.mount_workbench_assets()
    _register_routes(ctx)
    ctx.wire_job_handlers()
    ctx.initialize_job_executors()
    ctx.initialize_coach_scheduler()
    ctx.register_lifecycle()
    return ctx.app


def _runtime_data_dir() -> Path:
    return runtime_paths.resolve_data_root(DEFAULT_RUNTIME_DATA_DIR)


def _runtime_distribution_profile() -> str:
    manifest_path = os.environ.get("MEETING_COPILOT_RUNTIME_MANIFEST", "").strip()
    if not manifest_path:
        return "full"
    try:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "full"
    profile = str(manifest.get("distribution_profile") or "full").strip().lower()
    return profile if profile in {"base", "full"} else "full"


def create_runtime_app() -> FastAPI:
    """Build the process-level app with durable local session storage."""
    runtime_data_dir = _runtime_data_dir()
    managed_log_stream = ManagedRotatingLogStream(data_dir=runtime_data_dir)
    configure_logging(stream=managed_log_stream)
    distribution_profile = _runtime_distribution_profile()
    runtime_app = create_app(
        data_dir=runtime_data_dir,
        prewarm_funasr=distribution_profile != "base" and os.getenv("MEETING_COPILOT_PREWARM_FUNASR") == "1",
        semantic_projection_mode="llm_first",
    )
    runtime_app.state.distribution_profile = distribution_profile
    runtime_app.state.managed_log_path = str(managed_log_stream.rotator.path)
    runtime_app.state.managed_log_stream = managed_log_stream
    return runtime_app


app = create_runtime_app()


# Some integrations replace collaborators after an app has been created.
# Remember only the modules that imported the very same object under its
# original name, so that a temporary deletion can also be undone.
from sys import modules as _modules
from types import ModuleType as _ModuleType


def _legacy_bindings() -> dict[str, list[_ModuleType]]:
    prefixes = tuple(f"{__package__}.{part}." for part in ("services", "schemas", "routers"))
    facade = vars(_modules[__name__])
    bindings: dict[str, list[_ModuleType]] = {}
    for key, component in tuple(_modules.items()):
        if component is None or not key.startswith(prefixes):
            continue
        for name, value in vars(component).items():
            if not name.startswith("__") and name in facade and facade[name] is value:
                bindings.setdefault(name, []).append(component)
    return bindings


class _AppFacade(_ModuleType):
    def __setattr__(self, name, value):
        for component in _bindings.get(name, ()):
            if name not in vars(component) or vars(component)[name] is vars(self).get(name):
                setattr(component, name, value)
        super().__setattr__(name, value)

    def __delattr__(self, name):
        original = vars(self).get(name)
        super().__delattr__(name)
        for component in _bindings.get(name, ()):
            if name in vars(component) and vars(component)[name] is original:
                delattr(component, name)


_bindings = _legacy_bindings()
_modules[__name__].__class__ = _AppFacade
