from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse

from meeting_copilot_web_mvp import batch_transcribe, llm_service
from meeting_copilot_web_mvp import metrics as _metrics
from meeting_copilot_web_mvp.coach_ui_render_receipt import current_publication_receipt, normalize_receipt
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller
from meeting_copilot_web_mvp.storage_governance import UnsafeManagedPathError, preflight_meeting_storage

from ..asr.engine_registry import legacy_funasr_visible
from ..services.app_constants import _log
from ..services.live_history import _realtime_asr_providers


class WorkbenchMixin:
    def mark_v2_trace_ui_rendered(
        self,
        trace_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            trace = self.pipeline_traces.get(trace_id)
            try:
                job = self.v2_persistence.get_job(trace_id) if self.v2_persistence is not None else None
            except KeyError:
                job = None  # Existing Answer traces need not be durable coach jobs.
            metadata = (job or {}).get("request_context") or {}
            is_participation = metadata.get("profile") == "participation"
            if is_participation or any(
                key in payload for key in ("meeting_id", "job_id", "decision_id", "input_version")
            ):
                receipt = normalize_receipt(payload)
                if receipt is None or receipt["job_id"] != trace_id or self.v2_persistence is None:
                    raise ValueError("invalid_receipt")
                with self.v2_persistence._lock:
                    expected = current_publication_receipt(
                        self.v2_persistence,
                        meeting_id=receipt["meeting_id"],
                        job_id=trace_id,
                        decision_id=receipt["decision_id"],
                        event_seq=receipt["event_seq"],
                        now_ms=time.time_ns() // 1_000_000,
                    )
                    if expected != receipt or trace.meeting_id != receipt["meeting_id"] or trace.job_id != trace_id:
                        raise ValueError("invalid_receipt")
                    mark = trace.mark("ui_rendered", attributes=receipt)
                    trace.record_provenance_stage(
                        "ui_render_ack",
                        monotonic_ns=mark.monotonic_ns,
                        attributes={
                            "source": "formal_coach_ui.v1",
                            "event_seq": receipt["event_seq"],
                            "input_version": receipt["input_version"],
                        },
                    )
                return trace.to_dict()
            trace.mark(
                "ui_rendered",
                attributes={
                    "event_seq": int(payload.get("event_seq") or 0),
                    "draft_seq": int(payload.get("draft_seq") or 0),
                },
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail={"error": "ui_render_receipt_rejected"}) from exc
        return trace.to_dict()

    def workbench(self) -> Response:
        return self._workbench_v2_response()

    def _workbench_v2_response(self) -> Response:
        index_path = self.frontend_dist_dir / "index.html"
        if not index_path.is_file():
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "frontend_v2_not_built",
                    "message": "Run the frontend_v2 production build before serving it",
                },
            )
        return FileResponse(index_path, media_type="text/html; charset=utf-8")

    def get_metrics(self) -> dict[str, Any]:
        return _metrics.metrics.snapshot()

    def audio_check(self) -> dict[str, Any]:
        """Pre-meeting device check (G3): mic devices + ASR sidecars + LLM config."""
        devices: list[dict[str, Any]] = []
        mic_available = False
        mic_error: str | None = None
        try:
            import sounddevice as sd

            for i, d in enumerate(sd.query_devices()):
                if d.get("max_input_channels", 0) > 0:
                    devices.append({"index": i, "name": d.get("name"), "channels": d.get("max_input_channels")})
                    mic_available = True
        except Exception as exc:
            mic_error = str(exc)
            _log.warning("audio.check.mic_failed", error=str(exc))
        file_asr_available, file_provider = batch_transcribe.inspect_file_asr(self.data_dir_path)
        realtime_asr_providers = _realtime_asr_providers(self.data_dir_path)
        realtime_asr_available = bool(realtime_asr_providers)
        degradation = get_degradation_controller()
        recording_only = degradation.can_record_audio() and not degradation.can_run_asr()
        available = degradation.can_record_audio() and (recording_only or realtime_asr_available)
        return {
            "available": available,
            "recording_only": recording_only,
            "asr_available": realtime_asr_available and degradation.can_run_asr(),
            "mic_available": mic_available,
            "mic_devices": devices,
            "mic_error": mic_error,
            "file_asr_available": file_asr_available,
            "realtime_asr_available": realtime_asr_available,
            "realtime_asr_providers": realtime_asr_providers,
            "asr_readiness_summary": "realtime_ready"
            if realtime_asr_available
            else ("file_only" if file_asr_available else "unavailable"),
            "funasr_available": file_asr_available and file_provider == "local_funasr_batch",
            "legacy_funasr_visible": legacy_funasr_visible(),
            "sherpa_available": "sherpa_xasr_960" in realtime_asr_providers,
            "llm_configured": bool(llm_service.LlmConfig.from_env()),
            "degradation": degradation.to_status_dict(),
        }

    def v2_storage_preflight(
        self,
        expected_duration_seconds: float = 3_600,
        track_count: int = 1,
    ) -> dict[str, Any]:
        if self.data_dir_path is None:
            raise HTTPException(
                status_code=503,
                detail={"error": "managed_storage_unavailable"},
            )
        try:
            return preflight_meeting_storage(
                data_dir=self.data_dir_path,
                expected_duration_seconds=expected_duration_seconds,
                track_count=track_count,
            ).to_dict()
        except (UnsafeManagedPathError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def register_workbench(self, router: APIRouter) -> None:
        router.post("/v2/traces/{trace_id}/ui-rendered")(self.mark_v2_trace_ui_rendered)
        router.get("/workbench")(self.workbench)
        router.get("/metrics")(self.get_metrics)
        router.get("/audio/check")(self.audio_check)
        router.get("/v2/storage/preflight")(self.v2_storage_preflight)
