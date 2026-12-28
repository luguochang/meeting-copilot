from __future__ import annotations

import asyncio
import sqlite3
import time
from typing import Any, Mapping

import httpx

from meeting_copilot_web_mvp import desktop_parent_watchdog, llm_service
from meeting_copilot_web_mvp.pi_coach_runtime import configured_coach_runtime, pi_bridge_prewarm_enabled

from .app_constants import _log


class StartupMixin:
    async def _start_v2_executor(self) -> None:
        # Preserve the pre-lifespan injection contract used by replay and
        # integration callers. Such callers set only the legacy client before
        # entering ``TestClient``/ASGI lifespan, so creating fresh lane pools
        # would bypass their transport. This is an explicit compatibility
        # mode; production startup without an injected client remains fully
        # lane-isolated.
        legacy_client_injected = (
            getattr(self.app.state, "streaming_llm_client", None) is not None
            and getattr(self.app.state, "realtime_llm_client", None) is None
            and getattr(self.app.state, "correction_llm_client", None) is None
        )
        if legacy_client_injected:
            self.app.state.provider_lane_legacy_client_injection = True
        # The portable launcher uses a single trust store. Keep all five pools and their limits independent.
        tls = getattr(self.app.state, "provider_ssl_context", None)
        for lane, attribute in (
            ("general", "streaming_llm_client"),
            ("realtime", "realtime_llm_client"),
            ("answer", "answer_llm_client"),
            ("deep", "deep_llm_client"),
            ("correction", "correction_llm_client"),
        ):
            if legacy_client_injected and lane != "general":
                continue
            if getattr(self.app.state, attribute, None) is not None:
                continue
            options = llm_service.provider_httpx_options()
            if tls is not None:
                options["verify"] = tls
            max_connections = self.provider_lane_client_limits[lane]
            setattr(
                self.app.state,
                attribute,
                httpx.AsyncClient(
                    timeout=60.0,
                    **options,
                    limits=httpx.Limits(
                        max_connections=max_connections,
                        max_keepalive_connections=max_connections,
                    ),
                ),
            )
        if self.v2_executor is not None:
            if self.recording_export_executor is not None:
                await self.recording_export_executor.start()
            await self.v2_executor.start()
            if self.due_refresh_scheduler is not None:
                await self.due_refresh_scheduler.start()

    async def _start_pi_bridge_runtime(self) -> None:
        """Optionally warm the local Pi bridge before the first live turn.

        This only starts Node and waits for the bridge ``ready`` handshake. It
        never probes or calls the configured Provider; Provider readiness is a
        separate explicit operation. The prewarm switch remains opt-in so
        safe/demo and provider-free desktop launches keep their current
        process footprint.
        """

        enabled = pi_bridge_prewarm_enabled()
        status: dict[str, Any] = {
            "attempted": False,
            "enabled": enabled,
            "ready": False,
        }
        if not enabled:
            status["reason"] = "disabled_by_environment"
            self.app.state.pi_coach_prewarm = status
            return
        if configured_coach_runtime() != "pi":
            status["reason"] = "runtime_not_pi"
            self.app.state.pi_coach_prewarm = status
            return
        if not self._realtime_coach_enabled():
            status["reason"] = "coach_disabled"
            self.app.state.pi_coach_prewarm = status
            return
        try:
            provider_configured = llm_service.LlmConfig.from_env() is not None
        except (TypeError, ValueError):
            provider_configured = False
        if not provider_configured:
            status["reason"] = "provider_not_configured"
            self.app.state.pi_coach_prewarm = status
            return

        status["attempted"] = True
        result = await asyncio.to_thread(self.app.state.pi_coach_runtime.prewarm)
        if isinstance(result, Mapping):
            status.update(dict(result))
        if not status.get("ready"):
            _log.warning(
                "meeting.pi_coach.bridge_prewarm_failed",
                error_code=str(status.get("error_code") or "unknown"),
            )
        self.app.state.pi_coach_prewarm = status

    async def _start_data_governance(self) -> None:
        if self.data_governance_service is None or self.v2_persistence is None:
            return
        for deletion_job in self.v2_persistence.list_deletion_jobs(
            statuses=("pending", "running", "failed"),
        ):
            try:
                await asyncio.to_thread(
                    self.data_governance_service.execute_deletion_job,
                    job_id=str(deletion_job["id"]),
                    now_ms=time.time_ns() // 1_000_000,
                )
            except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
                _log.error(
                    "v2_deletion_recovery_failed",
                    deletion_job_id=deletion_job["id"],
                    meeting_id=deletion_job["meeting_id"],
                    error_class=type(exc).__name__,
                )
        try:
            retention_result = await asyncio.to_thread(
                self.data_governance_service.run_retention_if_due,
                now_ms=time.time_ns() // 1_000_000,
            )
            if retention_result.get("claimed"):
                _log.info(
                    "meeting.data_governance.retention_completed",
                    deletion_job_count=len(retention_result.get("deletion_jobs") or []),
                    error_count=len(retention_result.get("errors") or []),
                )
        except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
            _log.error(
                "meeting.data_governance.retention_failed",
                error_class=type(exc).__name__,
            )

    async def _start_recording_import_runtime(self) -> None:
        if not self._recording_import_runtime_ready() or self.v2_persistence is None:
            _log.warning("meeting.recording_import.runtime_unavailable")
            return
        recovered = await asyncio.to_thread(
            self.v2_persistence.recover_interrupted_import_jobs,
            now_ms=time.time_ns() // 1_000_000,
        )
        if recovered:
            _log.info("meeting.recording_import.recovered", count=recovered)
        existing = self.app.state.recording_import_worker_task
        if existing is not None and not existing.done():
            return
        self.recording_import_stop_event.clear()
        self.recording_import_wake_event.set()
        self.app.state.recording_import_worker_task = asyncio.create_task(
            self._recording_import_worker(),
            name="recording-import-worker",
        )

    async def _start_desktop_parent_watchdog(self) -> None:
        parent_pid = desktop_parent_watchdog.configured_parent_pid()
        if parent_pid is None:
            return
        self.app.state.desktop_parent_watchdog_task = asyncio.create_task(
            desktop_parent_watchdog.monitor_parent(parent_pid),
            name="desktop-parent-watchdog",
        )
