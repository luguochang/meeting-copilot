from __future__ import annotations

import asyncio
import os
import threading
import uuid
from typing import Any

from fastapi.staticfiles import StaticFiles

from meeting_copilot_web_mvp.correction_provider_availability import CorrectionProviderAvailability
from meeting_copilot_web_mvp.data_governance import DataGovernanceService
from meeting_copilot_web_mvp.llm_lane_locks import LaneLockRegistry, ProviderLaneRegistry
from meeting_copilot_web_mvp.pi_coach_pool import PiCoachRuntimePool
from meeting_copilot_web_mvp.pi_coach_runtime import PiCoachSidecar
from meeting_copilot_web_mvp.pipeline_trace import PipelineTraceCollector
from meeting_copilot_web_mvp.realtime_provider_circuit import RealtimeProviderCircuit
from meeting_copilot_web_mvp.realtime_slo import RealtimeSLOStore
from meeting_copilot_web_mvp.recording_export import RecordingExportExecutor
from meeting_copilot_web_mvp.recording_recovery import reconcile_and_recover_expired_recordings
from meeting_copilot_web_mvp.v2_pipeline import DueCoachRefreshScheduler, DurableJobExecutor

from ..asr.engine_lifecycle import EngineController
from .app_constants import REALTIME_PROVIDER_CIRCUIT_SCOPES, _log
from .pi_copilot_v2 import PiCopilotV2
from .runtime_policy import _positive_provider_lane_setting


class RuntimeSetupMixin:
    def initialize_runtime_services(self) -> None:
        self.engines = self.app.state.asr_engines = EngineController(
            self.data_dir_path, allow_demo=self.allow_fake_asr_fallback,
        )
        self.data_governance_service = (
            DataGovernanceService(
                persistence=self.v2_persistence,
                data_dir=self.data_dir_path,
                meeting_preparation_store=self.meeting_preparation_store,
                pre_purge=self._purge_legacy_meeting_projection,
            )
            if self.v2_persistence is not None and self.data_dir_path is not None
            else None
        )
        self.app.state.data_governance = self.data_governance_service
        self.realtime_slo = RealtimeSLOStore(
            state_path=(
                self.data_dir_path / "diagnostics" / "realtime-ai-slo.json" if self.data_dir_path is not None else None
            )
        )
        self.pipeline_traces = PipelineTraceCollector(
            max_traces=2_048,
            on_evict=self.realtime_slo.observe,
        )
        self.app.state.pipeline_traces = self.pipeline_traces
        self.app.state.realtime_slo = self.realtime_slo
        self.audio_active_marks: dict[str, int] = {}
        self.app.state.audio_active_marks = self.audio_active_marks
        self.recording_capture_lease_ms = 30_000
        self.recording_asset_locks: dict[str, threading.Lock] = {}
        self.recording_asset_locks_guard = threading.Lock()
        self.active_v2_capture_tasks: dict[str, set[asyncio.Task[Any]]] = {}
        self.app.state.active_v2_capture_tasks = self.active_v2_capture_tasks
        self.recording_import_wake_event = asyncio.Event()
        self.recording_import_stop_event = asyncio.Event()
        self.app.state.recording_import_worker_task = None
        self.app.state.desktop_parent_watchdog_task = None

    def initialize_coach_runtime(self) -> None:
        self.copilot_v2 = PiCopilotV2(self)
        evidence_registry_factory = self._create_evidence_registry if self.v2_persistence is not None else None
        try:
            self.app.state.pi_coach_runtime = PiCoachRuntimePool(
                sidecar_factory=PiCoachSidecar,
                evidence_registry_factory=evidence_registry_factory,
            )
        except TypeError:
            # Test doubles and older embedders may still expose the zero-arg
            # sidecar constructor; production sidecars use the registry path.
            self.app.state.pi_coach_runtime = PiCoachRuntimePool(sidecar_factory=PiCoachSidecar)
        self.app.state.pi_coach_prewarm = {
            "attempted": False,
            "enabled": False,
            "ready": False,
        }
        self.app.state.streaming_llm_client = None
        self.app.state.realtime_llm_client = None
        self.app.state.answer_llm_client = None
        self.app.state.deep_llm_client = None
        self.app.state.correction_llm_client = None
        # Older integrations replace ``streaming_llm_client`` before lifespan
        # startup (usually with a MockTransport). Keep that injection usable for
        # every LLM lane while the caller migrates to explicit lane clients. The
        # flag is set only when startup observes that legacy-only shape; normal
        # startup still creates three independent pools.
        self.app.state.provider_lane_legacy_client_injection = False

    def initialize_import_worker(self) -> None:
        self.app.state.commit_v2_final = self._commit_v2_final

        self.import_runtime_methods = (
            "create_import_job",
            "get_import_job",
            "list_import_jobs",
            "claim_import_job",
            "update_import_job_stage",
            "complete_import_job",
            "fail_import_job",
            "recover_interrupted_import_jobs",
        )
        self.import_worker_id = f"recording-import-{uuid.uuid4().hex}"
        self.import_lease_ms = 30_000
        self.import_heartbeat_seconds = 5.0
        # A user retry grants one recovery attempt in this process. Reboot, GET,
        # automatic lease recovery and unrelated uploads cannot unlock a worker.
        self.import_manual_recoveries: dict[str, object] = {}

        class _ImportLeaseLost(RuntimeError):
            pass

        class _FileAsrComponentMissing(RuntimeError):
            pass

        self._ImportLeaseLost = _ImportLeaseLost
        self._FileAsrComponentMissing = _FileAsrComponentMissing

    def wire_capture(self) -> None:
        self.app.state.record_audio_active = self._record_audio_active
        self.app.state.record_v2_audio_chunk = self._record_v2_audio_chunk
        self.app.state.begin_v2_recording = self._begin_v2_recording
        self.app.state.heartbeat_v2_recording = self._heartbeat_v2_recording
        self.app.state.seal_v2_recording = self._seal_v2_recording
        self.provider_probe_cache: dict[str, Any] = {
            "key": None,
            "expires_at_monotonic": 0.0,
            "result": None,
            "circuit_identity_generation": None,
        }
        self.text_probe_cache: dict[str, Any] = {}

    def initialize_provider_lanes(self) -> None:
        self.realtime_provider_circuits = {
            scope: RealtimeProviderCircuit(
                failure_threshold=2,
                cooldown_seconds=15.0,
                # Use the application database when the production SQLite path is
                # active. Each scope still needs its own in-process instance for
                # memory-only deployments because that circuit implementation
                # intentionally owns only one active identity at a time.
                persistence=self.v2_persistence,
            )
            for scope in REALTIME_PROVIDER_CIRCUIT_SCOPES
        }
        self.realtime_provider_circuit = self.realtime_provider_circuits["pi_realtime"]
        self.app.state.realtime_provider_circuit = self.realtime_provider_circuit
        self.app.state.realtime_provider_circuits = self.realtime_provider_circuits
        self.correction_availability = CorrectionProviderAvailability(persistence=self.v2_persistence)
        self.app.state.correction_provider_availability = self.correction_availability
        self.llm_lane_locks = LaneLockRegistry()
        self.provider_lane_registry = ProviderLaneRegistry(
            realtime_max_active=_positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_REALTIME_MAX_IN_FLIGHT",
                1,
            ),
            deep_max_active=_positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_DEEP_MAX_IN_FLIGHT",
                1,
            ),
            correction_max_active=_positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_CORRECTION_MAX_IN_FLIGHT",
                1,
            ),
        )
        self.app.state.llm_lane_locks = self.llm_lane_locks
        self.app.state.llm_session_locks = self.llm_lane_locks._locks
        self.app.state.provider_lane_registry = self.provider_lane_registry
        # Compatibility for diagnostics/tests written before provider lanes were
        # split. This object no longer performs cross-lane priority exclusion.
        self.app.state.provider_priority_arbiter = self.provider_lane_registry

    def configure_provider_clients(self) -> None:
        self.provider_lane_client_limits = {
            "general": _positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_GENERAL_MAX_CONNECTIONS",
                8,
            ),
            "realtime": _positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_REALTIME_MAX_CONNECTIONS",
                2,
            ),
            "answer": _positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_ANSWER_MAX_CONNECTIONS",
                2,
            ),
            "deep": _positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_DEEP_MAX_CONNECTIONS",
                2,
            ),
            "correction": _positive_provider_lane_setting(
                "MEETING_COPILOT_PROVIDER_CORRECTION_MAX_CONNECTIONS",
                1,
            ),
        }
        self.app.state.provider_lane_client_config = {
            lane: {
                "max_connections": max_connections,
                "config_source": f"MEETING_COPILOT_PROVIDER_{lane.upper()}_MAX_CONNECTIONS",
            }
            for lane, max_connections in self.provider_lane_client_limits.items()
        }
        self.app.state.provider_client_for_lane = self._provider_client_for_lane
        self.app.state.sync_realtime_provider_reservations = self._sync_realtime_provider_reservations
        self.app.state.sync_deep_provider_reservations = self._sync_deep_provider_reservations

        self.settings_write_lock = threading.Lock()

    def mount_workbench_assets(self) -> None:
        if self.frontend_dist_dir.joinpath("assets").is_dir():
            self.app.mount(
                "/workbench-assets",
                StaticFiles(directory=self.frontend_dist_dir),
                name="workbench-v2-assets",
            )

    def wire_job_handlers(self) -> None:
        self.app.state.v2_discussion_state_job_handler_impl = self._default_v2_discussion_state_handler
        self.app.state.v2_intelligence_job_handler_impl = self._default_v2_intelligence_job_handler
        self.app.state.v2_correction_job_handler_impl = self._default_v2_correction_job_handler
        self.app.state.v2_correction_job_handler_async_impl = self._default_v2_correction_job_handler_realtime
        self.app.state._v2_default_correction_job_handler = self.app.state.v2_correction_job_handler_impl
        self.app.state.v2_suggestion_job_handler_impl = self._default_v2_suggestion_job_handler
        self.app.state.v2_answer_job_handler_impl = self._default_v2_answer_job_handler
        self.app.state.wait_for_v2_correction_jobs = self._wait_for_v2_correction_jobs
        self.app.state.v2_post_job_handler_impls = {
            "minutes": self._run_v2_minutes_job,
            "approach": self._run_v2_approach_job,
            "index": self._run_v2_index_job,
        }
        self.app.state.execute_v2_deletion_job = self._execute_v2_deletion_job

    def initialize_job_executors(self) -> None:
        self.recording_export_executor: RecordingExportExecutor | None = None
        if self.v2_persistence is not None and self.data_dir_path is not None:
            self.recording_export_executor = RecordingExportExecutor(
                self.v2_persistence,
                export_handler=self._run_recording_export,
                capture_recovery_handler=lambda now_ms: reconcile_and_recover_expired_recordings(
                    self.v2_persistence,
                    data_dir=self.data_dir_path,
                    now_ms=now_ms,
                ),
            )
        self.app.state.recording_export_executor = self.recording_export_executor
        self.app.state.record_v2_job_lifecycle = self._record_v2_job_lifecycle

        self.v2_executor: DurableJobExecutor | None = None
        if self.v2_persistence is not None:
            self.v2_executor = DurableJobExecutor(
                self.v2_persistence,
                correction_handler=self._run_v2_correction_job,
                suggestion_handler=self._run_v2_suggestion_job,
                additional_handlers={
                    "answer": self._run_v2_answer_job,
                    "intelligence": self._run_v2_intelligence_job,
                    "pi_deep": self._run_v2_intelligence_job,
                    "discussion_state": self._run_v2_intelligence_job,
                    "minutes": lambda job: self._dispatch_v2_post_job("minutes", job),
                    "approach": lambda job: self._dispatch_v2_post_job("approach", job),
                    "index": lambda job: self._dispatch_v2_post_job("index", job),
                },
                retry_observer=self.pipeline_traces.record_retry,
                cancellation_observer=self.pipeline_traces.record_cancelled,
                lifecycle_observer=self._record_v2_job_lifecycle,
                include_lifecycle_metadata=True,
            )
        self.app.state.v2_executor = self.v2_executor

    def initialize_coach_scheduler(self) -> None:
        self.due_refresh_scheduler: DueCoachRefreshScheduler | None = None
        if self.v2_persistence is not None and self.v2_executor is not None:
            try:
                due_refresh_interval_ms = max(
                    250,
                    min(
                        10_000,
                        int(os.environ.get("MEETING_COPILOT_COACH_DUE_REFRESH_INTERVAL_MS", "1000")),
                    ),
                )
            except (TypeError, ValueError):
                due_refresh_interval_ms = 1_000
            self.due_refresh_scheduler = DueCoachRefreshScheduler(
                self._refresh_due_coach_items,
                interval_ms=due_refresh_interval_ms,
                logger=_log,
            )
        self.app.state.coach_due_refresh_scheduler = self.due_refresh_scheduler
        # Keep the exact production callback available to focused integration
        # tests and diagnostics without starting a second scheduler loop.
        self.app.state.refresh_due_coach_items = self._refresh_due_coach_items

    def register_lifecycle(self) -> None:
        self.app.router.add_event_handler("startup", self._recover_abandoned_desktop_recordings)
        self.app.router.add_event_handler("startup", self._start_funasr_resident_worker)
        self.app.router.add_event_handler("startup", self._start_desktop_parent_watchdog)
        self.app.router.add_event_handler("startup", self._start_data_governance)
        self.app.router.add_event_handler("startup", self._start_pi_bridge_runtime)
        self.app.router.add_event_handler("startup", self.copilot_v2.start)
        self.app.router.add_event_handler("startup", self._start_v2_executor)
        self.app.router.add_event_handler("startup", self._start_recording_import_runtime)
        if self.app.state.transcript_recovery is not None:
            self.app.router.add_event_handler("startup", self.app.state.transcript_recovery.start)
        self.app.router.add_event_handler("shutdown", self._stop_desktop_parent_watchdog)
        self.app.router.add_event_handler("shutdown", self._stop_active_v2_capture_tasks)
        self.app.router.add_event_handler("shutdown", self.copilot_v2.stop)
        self.app.router.add_event_handler("shutdown", self._stop_recording_import_runtime)
        if self.app.state.transcript_recovery is not None:
            self.app.router.add_event_handler("shutdown", self.app.state.transcript_recovery.stop)
        self.app.router.add_event_handler("shutdown", self._stop_v2_executor)
        self.app.router.add_event_handler("shutdown", self._stop_recording_export_executor)
        self.app.router.add_event_handler("shutdown", self._checkpoint_realtime_slo)
        self.app.router.add_event_handler("shutdown", self._close_pi_coach_runtime)
        self.app.router.add_event_handler("shutdown", self._close_provider_lane_clients)
        self.app.router.add_event_handler("shutdown", self._stop_funasr_resident_worker)
        self.app.router.add_event_handler("shutdown", self._close_created_sqlite_repositories)
