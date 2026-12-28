from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from meeting_copilot_web_mvp import asr_stream, llm_service
from meeting_copilot_web_mvp.application_schema import bootstrap_application_schema, safe_schema_migration_report
from meeting_copilot_web_mvp.asr_live_repository import InMemoryAsrLiveSessionRepository
from meeting_copilot_web_mvp.capability_pack_manager import CapabilityPackManager
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller
from meeting_copilot_web_mvp.knowledge_api import mount_knowledge_api
from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository
from meeting_copilot_web_mvp.local_api_auth import LOCAL_API_TOKEN_ENV, LocalApiAuthMiddleware, token_status
from meeting_copilot_web_mvp.meeting_preparation import MeetingPreparationStore
from meeting_copilot_web_mvp.memory_api import mount_memory_api
from meeting_copilot_web_mvp.memory_jobs_api import mount_memory_jobs_api
from meeting_copilot_web_mvp.preparation_jobs_api import mount_preparation_jobs_api
from meeting_copilot_web_mvp.project_export_api import mount_project_export_api
from meeting_copilot_web_mvp.project_outcomes_api import mount_project_outcomes_api
from meeting_copilot_web_mvp.project_reconcile_api import mount_project_reconcile_api
from meeting_copilot_web_mvp.provider_config_store import ProviderConfigStore
from meeting_copilot_web_mvp.repository import InMemorySessionRepository
from meeting_copilot_web_mvp.source_library_api import mount_source_library_api
from meeting_copilot_web_mvp.sqlite_repository import (
    InMemorySettingsUsageRepository,
    SqliteAsrLiveSessionRepository,
    SqlitePersistenceCoordinator,
    SqliteSessionRepository,
    SqliteSettingsUsageRepository,
    migrate_json_to_sqlite,
)
from meeting_copilot_web_mvp.storage_governance import ensure_private_directory, harden_managed_storage_permissions
from meeting_copilot_web_mvp.v2_migration import MigrationExecutionError, MigrationPreflightError, migrate_v1_to_v2
from meeting_copilot_web_mvp.v2_persistence import V2Persistence

from ..schemas.settings import SettingsPayload
from .app_constants import FRONTEND_V2_DIST_DIR, _log
from .runtime_policy import _configured_intelligence_debounce_for_app


class ApplicationSetupMixin:
    def configure_http(self) -> None:
        configured_workers = max(
            int(os.environ.get("WEB_CONCURRENCY") or 1),
            int(os.environ.get("UVICORN_WORKERS") or 1),
        )
        if configured_workers != 1:
            raise RuntimeError("Talktrace LLM single-flight requires a single worker runtime")
        # A sidecar process belongs to one app instance. A newly constructed app
        # must not inherit that older instance's crashed/restart-failed marker.
        degradation = get_degradation_controller()
        if degradation.reason.startswith(("asr_sidecar_crashed:", "asr_sidecar_restart_failed:")):
            degradation.reset()
        self.app = FastAPI(title="Talktrace Local API")
        self.frontend_dist_dir = (
            Path(self.frontend_dir).expanduser().resolve() if self.frontend_dir is not None else FRONTEND_V2_DIST_DIR
        )

        self.local_api_token = os.environ.get(LOCAL_API_TOKEN_ENV, "").strip()
        self.app.state.local_api_auth = token_status(self.local_api_token)
        self.app.add_middleware(
            CORSMiddleware,
            allow_origins=[
                "http://127.0.0.1:8765",
                "http://localhost:8765",
                "tauri://localhost",
            ],
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["*"],
        )
        self.app.add_middleware(LocalApiAuthMiddleware, token=self.local_api_token)

    def initialize_storage(self) -> None:
        if self.repository is not None and self.data_dir is not None:
            raise ValueError("repository and data_dir cannot both be provided")
        self.data_dir_path = Path(self.data_dir) if self.data_dir is not None else None
        self.meeting_preparation_store: MeetingPreparationStore | None = None
        self.sqlite_repositories: list[Any] = []
        self.persistence_coordinator: SqlitePersistenceCoordinator | None = None
        self.v2_persistence: V2Persistence | None = None
        self.v2_migration_report: dict[str, Any] | None = None
        self.application_schema_migration_report = safe_schema_migration_report(None)
        if self.repository is not None:
            self.repo = self.repository
            self.asr_live_repo = InMemoryAsrLiveSessionRepository()
        elif self.data_dir is not None:
            self._initialize_sqlite()
        else:
            self.repo = InMemorySessionRepository()
            self.asr_live_repo = InMemoryAsrLiveSessionRepository()

    def _initialize_sqlite(self) -> None:
        self.data_dir_path = ensure_private_directory(self.data_dir_path)
        harden_managed_storage_permissions(self.data_dir_path)
        self.db_path = self.data_dir_path / "meeting_copilot.db"
        if self.db_path.is_dir():
            raise RuntimeError("Application SQLite schema bootstrap failed: database_path_is_directory")
        try:
            schema_result = bootstrap_application_schema(self.db_path)
        except Exception as exc:
            error_class = type(exc).__name__
            _log.error(
                "meeting.application_schema.bootstrap_failed",
                error_class=error_class,
            )
            raise RuntimeError(f"Application SQLite schema bootstrap failed: {error_class}") from None
        self.application_schema_migration_report = safe_schema_migration_report(schema_result)
        try:
            migrate_json_to_sqlite(self.data_dir, str(self.db_path))
        except Exception as exc:
            raise RuntimeError(f"SQLite migration failed: {exc}") from exc
        try:
            self.v2_migration_report = migrate_v1_to_v2(self.db_path)
        except (MigrationPreflightError, MigrationExecutionError) as exc:
            self.v2_migration_report = getattr(exc, "report", None) or {
                "status": "failed",
                "error_class": type(exc).__name__,
            }
            _log.error(
                "meeting.v2.shadow_migration_failed",
                error_class=type(exc).__name__,
            )
        self.meeting_preparation_store = MeetingPreparationStore(self.data_dir_path / "meeting_preparation")
        self.repo = SqliteSessionRepository(self.data_dir_path)
        self.asr_live_repo = SqliteAsrLiveSessionRepository(self.data_dir_path)
        self.persistence_coordinator = SqlitePersistenceCoordinator(self.data_dir_path)
        self.v2_persistence = V2Persistence(
            self.db_path,
            semantic_projection_mode=self.semantic_projection_mode,
            projection_clock_ms=lambda: time.time_ns() // 1_000_000,
            intelligence_debounce_ms=_configured_intelligence_debounce_for_app(self.semantic_projection_mode),
        )
        self.sqlite_repositories.extend(
            [self.repo, self.asr_live_repo, self.persistence_coordinator, self.v2_persistence]
        )

    def initialize_capabilities(self) -> None:
        self.capability_manager: CapabilityPackManager | None = None
        if self.data_dir_path is not None:
            desktop_runtime = os.environ.get("MEETING_COPILOT_DESKTOP_RUNTIME") == "1"
            capability_root = (
                self.data_dir_path.parent / "capability-packs"
                if desktop_runtime
                else self.data_dir_path / "capability-packs"
            )
            runtime_manifest_value = os.environ.get("MEETING_COPILOT_RUNTIME_MANIFEST", "").strip()
            source_runtime_bundle = (
                Path(runtime_manifest_value).expanduser().resolve(strict=False).parent
                if runtime_manifest_value
                else None
            )
            self.capability_manager = CapabilityPackManager(
                capability_root,
                source_runtime_bundle=source_runtime_bundle,
                app_version=os.environ.get("MEETING_COPILOT_APP_VERSION", "0.1.0"),
                download_page_url=os.environ.get("MEETING_COPILOT_ASR_OFFLINE_DOWNLOAD_URL"),
            )
        self.app.state.capability_manager = self.capability_manager
        self.default_settings = SettingsPayload().model_dump(mode="json")
        if self.data_dir_path is not None:
            self.settings_usage_repo = SqliteSettingsUsageRepository(self.data_dir_path, self.default_settings)
            self.sqlite_repositories.append(self.settings_usage_repo)
        else:
            self.settings_usage_repo = InMemorySettingsUsageRepository(self.default_settings)
        self.web_provider_config_store = (
            ProviderConfigStore(self.data_dir_path)
            if self.data_dir_path is not None and os.environ.get("MEETING_COPILOT_DESKTOP_RUNTIME") != "1"
            else None
        )
        self.web_provider_config_error: str | None = None

    def restore_provider(self) -> None:
        if self.web_provider_config_store is not None:
            try:
                stored_provider = self.web_provider_config_store.load()
                if stored_provider is not None:
                    llm_service.configure_runtime(
                        base_url=str(stored_provider["base_url"]),
                        api_key=str(stored_provider["api_key"]),
                        model=str(stored_provider["model"]),
                        realtime_model=(
                            str(stored_provider["realtime_model"]) if stored_provider.get("realtime_model") else None
                        ),
                        realtime_model_source=(
                            str(stored_provider["realtime_model_source"])
                            if stored_provider.get("realtime_model_source")
                            else None
                        ),
                        correction_model=(
                            str(stored_provider["correction_model"])
                            if stored_provider.get("correction_model")
                            else None
                        ),
                        correction_model_source=(
                            str(stored_provider["correction_model_source"])
                            if stored_provider.get("correction_model_source")
                            else None
                        ),
                        provider_label=str(stored_provider.get("provider_label") or "openai_compatible_gateway"),
                        api_style=str(stored_provider.get("api_style") or "chat_completions"),
                    )
            except (OSError, TypeError, ValueError) as exc:
                self.web_provider_config_error = "本地 AI 配置无效，请重新保存"
                _log.warning(
                    "provider.web_config.load_failed",
                    error_type=type(exc).__name__,
                )

    def expose_repositories(self) -> None:
        self.app.state.asr_live_repository = self.asr_live_repo
        self.app.state.session_repository = self.repo
        self.app.state.settings_usage_repository = self.settings_usage_repo
        self.app.state.sqlite_repositories = self.sqlite_repositories
        self.app.state.persistence_coordinator = self.persistence_coordinator
        self.app.state.v2_persistence = self.v2_persistence
        self.app.state.v2_migration_report = self.v2_migration_report
        self.app.state.application_schema_migration_report = self.application_schema_migration_report
        self.app.state.meeting_preparation_store = self.meeting_preparation_store
        self.app.state.web_provider_config_store = self.web_provider_config_store
        self.app.state.web_provider_config_error = self.web_provider_config_error
        self.app.state.llm_first_event_contexts = {}
        self.app.state.asr_stream = asr_stream
        self.live_profile_guard = threading.RLock()
        self.capture_input_meetings: set[str] = set()
        self.app.state.live_analysis_profile_for_meeting = self._live_analysis_profile

    def mount_external_apis(self) -> None:
        self.knowledge_repository = (
            KnowledgeRepository(self.db_path)
            if self.data_dir_path is not None and self.v2_persistence is not None
            else None
        )
        if self.knowledge_repository is not None:
            self.sqlite_repositories.append(self.knowledge_repository)
        from ..routers.knowledge_closure import mount_knowledge_closure
        from .knowledge_summary import configure_summary

        configure_summary(self.app, self.knowledge_repository, context=self)
        mount_knowledge_api(self.app, self.knowledge_repository, self.data_dir_path)
        mount_project_outcomes_api(self.app, self.knowledge_repository)
        mount_project_export_api(self.app, self.knowledge_repository)
        mount_source_library_api(self.app, self.knowledge_repository, self.v2_persistence)
        mount_project_reconcile_api(self.app, self.knowledge_repository, self.app.state.project_outcomes)
        mount_memory_api(self.app, self.knowledge_repository)
        mount_memory_jobs_api(self.app, self.knowledge_repository)
        mount_preparation_jobs_api(self.app, self.knowledge_repository, self.app.state.project_outcomes)
        from ..meeting_materials_api import mount_meeting_materials_api

        mount_meeting_materials_api(self.app, self.knowledge_repository, self.data_dir_path)
        from ..transcript_recovery_api import mount_transcript_recovery_api

        mount_transcript_recovery_api(self.app, self.v2_persistence, self.data_dir_path)
        mount_knowledge_closure(self)
