from __future__ import annotations

import asyncio
import os
import time
from typing import Any

from meeting_copilot_web_mvp import asr_refiner, asr_stream
from meeting_copilot_web_mvp.recording_recovery import reconcile_and_recover_abandoned_recordings

from ..asr.sidecar_manager import take_prewarmed_manager
from .app_constants import _log
from .runtime_tasks import _cancel_active_capture_tasks


class ShutdownMixin:
    async def _start_funasr_resident_worker(self) -> None:
        # Realtime FunASR remains prewarmed for full desktop compatibility.
        # Offline prewarm is meeting-selected: startup cannot know whether the
        # user will select local refinement or LLM-only correction. A local
        # meeting's native retain lease (or explicit preparation action) owns
        # that preparation; LLM-only never requests or waits for it.
        refiner_policy = asr_refiner.realtime_refiner_policy()
        refiner_available = asr_refiner.refinement_capability().get("status") == "ready"
        # Load online ASR first. Offline admission must measure what remains
        # after that load, rather than racing a second heavyweight cold start.
        realtime_ready = False
        refiner_ready = False
        if self.prewarm_funasr:
            realtime_ready = bool(await asyncio.to_thread(asr_stream.prewarm_funasr_resident_manager))
            if realtime_ready:
                self.engines.adopt_prewarm(take_prewarmed_manager())
            else:
                await asyncio.to_thread(asr_stream.shutdown_funasr_resident_manager)
        self.app.state.funasr_resident_prewarm_ready = realtime_ready
        self.app.state.funasr_refiner_prewarm_ready = refiner_ready
        self.app.state.funasr_refiner_policy = refiner_policy
        _log.info(
            "asr.refiner.startup_policy",
            mode=refiner_policy["mode"],
            source=refiner_policy["source"],
            prewarm_enabled=refiner_policy["prewarm_enabled"],
            refiner_available=refiner_available,
            degradation_reason=refiner_policy["degradation_reason"],
            warning=refiner_policy["warning"],
        )
        if self.prewarm_funasr and os.environ.get("MEETING_COPILOT_DESKTOP_RUNTIME") == "1" and not realtime_ready:
            raise RuntimeError("packaged desktop FunASR resident worker failed to become ready")

    async def _recover_abandoned_desktop_recordings(self) -> None:
        if (
            os.environ.get("MEETING_COPILOT_DESKTOP_RUNTIME") != "1"
            or self.v2_persistence is None
            or self.data_dir_path is None
        ):
            return
        recovered = await asyncio.to_thread(
            reconcile_and_recover_abandoned_recordings,
            self.v2_persistence,
            data_dir=self.data_dir_path,
            now_ms=time.time_ns() // 1_000_000,
        )
        if recovered:
            _log.warning(
                "meeting.recording.runtime_restart_recovered",
                count=len(recovered),
            )

    async def _stop_desktop_parent_watchdog(self) -> None:
        task = self.app.state.desktop_parent_watchdog_task
        self.app.state.desktop_parent_watchdog_task = None
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _stop_active_v2_capture_tasks(self) -> None:
        cancelled_count = await _cancel_active_capture_tasks(self.active_v2_capture_tasks)
        if cancelled_count:
            _log.info("meeting.capture.shutdown_cancelled", count=cancelled_count)

    async def _stop_recording_import_runtime(self) -> None:
        task = self.app.state.recording_import_worker_task
        self.app.state.recording_import_worker_task = None
        if task is None:
            return
        self.recording_import_stop_event.set()
        self.recording_import_wake_event.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _stop_v2_executor(self) -> None:
        if self.due_refresh_scheduler is not None:
            await self.due_refresh_scheduler.stop()
        if self.v2_executor is not None:
            await self.v2_executor.stop()

    async def _stop_recording_export_executor(self) -> None:
        if self.recording_export_executor is not None:
            await self.recording_export_executor.stop()

    async def _close_provider_lane_clients(self) -> None:
        clients: list[Any] = []
        for attribute in (
            "streaming_llm_client",
            "realtime_llm_client",
            "answer_llm_client",
            "deep_llm_client",
            "correction_llm_client",
        ):
            client = getattr(self.app.state, attribute, None)
            setattr(self.app.state, attribute, None)
            if client is not None and all(client is not existing for existing in clients):
                clients.append(client)
        for client in clients:
            if not client.is_closed:
                await client.aclose()

    async def _close_pi_coach_runtime(self) -> None:
        runtime = self.app.state.pi_coach_runtime
        if runtime is not None:
            await asyncio.to_thread(runtime.close)

    async def _checkpoint_realtime_slo(self) -> None:
        await asyncio.to_thread(
            self.realtime_slo.checkpoint,
            active_traces=self.pipeline_traces.slo_snapshots(),
        )

    async def _stop_funasr_resident_worker(self) -> None:
        await asyncio.to_thread(self.engines.close)
        await asyncio.gather(
            asyncio.to_thread(asr_stream.shutdown_funasr_resident_manager),
            asyncio.to_thread(asr_refiner.shutdown_refiner_worker),
        )
