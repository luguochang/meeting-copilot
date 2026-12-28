from __future__ import annotations

import inspect
import platform
from typing import Any

from fastapi import Response

from meeting_copilot_web_mvp import (
    asr_refiner,
    batch_transcribe,
    diagnostic_bundle,
    llm_service,
    provider_config_runtime,
)
from meeting_copilot_web_mvp import (
    metrics as _metrics,
)
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller

from .app_constants import REALTIME_COACH_SOFT_CUTOFF_MS
from .live_history import _realtime_asr_providers
from .provider_policy import _realtime_provider_identity


def _probe_realtime_providers(data_dir):
    # Older embedders supply a zero-argument provider probe via the app facade.
    if not inspect.signature(_realtime_asr_providers).parameters:
        return _realtime_asr_providers()
    return _realtime_asr_providers(data_dir)


class ProviderDiagnosticsMixin:
    def providers_health(self) -> dict[str, Any]:
        llm_config = llm_service.LlmConfig.from_env()
        llm_meta = llm_service.provider_metadata(llm_config)
        llm_runtime_status = provider_config_runtime.get_status(llm_config).to_dict()
        realtime_circuit = self.realtime_provider_circuit.snapshot(_realtime_provider_identity(llm_config)).to_dict()
        probe_realtime_ready = llm_runtime_status.get("realtime_ready")
        circuit_open = realtime_circuit.get("state") != "closed"
        effective_realtime_ready = (
            bool(probe_realtime_ready) and not circuit_open
            if probe_realtime_ready is not None
            else probe_realtime_ready
        )
        (
            realtime_asr_providers,
            file_provider,
            resident_file_asr_available,
            file_asr_available,
            degradation_status,
        ) = self._asr_and_degradation_health(
            realtime_circuit,
        )
        return {
            "schema_version": "provider_health.v1",
            "llm": self._llm_provider_health(
                llm_meta,
                llm_config,
                llm_runtime_status,
                effective_realtime_ready,
                probe_realtime_ready,
                realtime_circuit,
                circuit_open,
            ),
            "realtime_circuit": realtime_circuit,
            "asr": {
                "file_provider": (
                    file_provider
                    if file_provider
                    else "local_funasr_resident_file"
                    if resident_file_asr_available
                    else "unavailable"
                ),
                "file_asr_available": file_asr_available,
                "realtime_providers": realtime_asr_providers,
                "realtime_asr_available": bool(realtime_asr_providers),
            },
            "remote_asr": {
                "default_enabled": False,
                "enabled": False,
                "providers": [],
                "adapter_contract": "optional_openai_compatible_or_vendor_adapter_disabled_by_default",
            },
            "cost_policy": {
                "default_paid_services": ["llm_gateway_when_ai_analysis_enabled"],
                "remote_asr_default_enabled": False,
                "raw_audio_uploaded_by_default": False,
            },
            "degradation": degradation_status,
        }

    def _llm_provider_health(
        self,
        llm_meta,
        llm_config,
        llm_runtime_status,
        effective_realtime_ready,
        probe_realtime_ready,
        realtime_circuit,
        circuit_open,
    ):
        return {
            "configured": bool(llm_meta.get("configured_from_env")),
            "provider": str(llm_meta.get("provider") or "not_configured"),
            "model": str(llm_meta.get("model") or "not_called"),
            "realtime_model": str(llm_meta.get("realtime_model") or "not_called"),
            "realtime_model_source": str(llm_meta.get("realtime_model_source") or "not_configured"),
            "realtime_model_explicit": bool(llm_meta.get("realtime_model_explicit", False)),
            "realtime_model_warning": llm_meta.get("realtime_model_warning"),
            "correction_model": str(llm_meta.get("correction_model") or "not_called"),
            "correction_model_source": str(llm_meta.get("correction_model_source") or "not_configured"),
            "correction_model_explicit": bool(llm_meta.get("correction_model_explicit", False)),
            "correction_model_warning": llm_meta.get("correction_model_warning"),
            "api_style": str(llm_meta.get("api_style") or "not_configured"),
            "is_mock": bool(llm_meta.get("is_mock", False)),
            "credential_configured": llm_config is not None,
            # Keep health self-contained for preflight clients that cannot
            # reach the separate status route during a transient startup.
            "runtime_synced": bool(llm_runtime_status.get("runtime_synced")),
            "probe_status": llm_runtime_status.get("probe_status", "not_run"),
            "text_probe_status": self._text_probe_status(llm_config),
            "operational": llm_runtime_status.get("operational"),
            # A successful tiny probe is not enough to claim the shared
            # realtime lane is usable after its circuit has opened.
            "realtime_ready": effective_realtime_ready,
            "realtime_probe_ready": probe_realtime_ready,
            "realtime_readiness_reason": (
                str(realtime_circuit.get("reason") or "realtime_provider_unavailable")
                if circuit_open
                else "probe_ready"
                if probe_realtime_ready is True
                else "probe_not_ready"
            ),
            "probe_latency_ms": llm_runtime_status.get("probe_latency_ms"),
            "probe_usage": llm_runtime_status.get("probe_usage"),
            "realtime_cutoff_ms": llm_runtime_status.get(
                "realtime_cutoff_ms",
                REALTIME_COACH_SOFT_CUTOFF_MS,
            ),
        }

    def _asr_and_degradation_health(self, realtime_circuit):
        realtime_asr_providers = _probe_realtime_providers(self.data_dir_path)
        batch_file_asr_available, provider = batch_transcribe.inspect_file_asr(self.data_dir_path)
        resident_file_asr_available = (
            not batch_file_asr_available and provider == "local_funasr_batch"
            and asr_refiner.refinement_capability().get("status") == "ready"
        )
        file_asr_available = batch_file_asr_available or resident_file_asr_available
        degradation_status = get_degradation_controller().to_status_dict()
        if realtime_circuit.get("state") != "closed":
            degradation_status = {
                **degradation_status,
                "level": max(1, int(degradation_status.get("level") or 0)),
                "label": "AI 实时通道暂不可用",
                "reason": str(realtime_circuit.get("reason") or "realtime_provider_unavailable"),
                "can_generate_suggestions": False,
                "can_call_llm": False,
            }
        return (
            realtime_asr_providers,
            provider if batch_file_asr_available else None,
            resident_file_asr_available,
            file_asr_available,
            degradation_status,
        )

    def export_diagnostic_bundle(self) -> Response:
        provider_status = self._diagnostic_provider_health()
        counters = _metrics.metrics.snapshot()

        def latency_metrics(prefix: str) -> dict[str, Any]:
            values: dict[str, Any] = {}
            count = counters.get(f"{prefix}_count")
            average = counters.get(f"{prefix}_avg_ms")
            maximum = counters.get(f"{prefix}_max_ms")
            if count is not None:
                values["observation_count"] = count
            if average is not None:
                values["avg_latency_ms"] = average
            if maximum is not None:
                values["max_latency_ms"] = maximum
            return values

        slo_stage_metrics = self._diagnostic_slo_metrics()

        snapshot = self._diagnostic_snapshot(provider_status, latency_metrics, slo_stage_metrics)
        payload = diagnostic_bundle.build_diagnostic_bundle_bytes(snapshot)
        return Response(
            content=payload,
            media_type="application/zip",
            headers={
                "Content-Disposition": ('attachment; filename="meeting-copilot-diagnostics.zip"'),
                "Cache-Control": "no-store",
            },
        )

    def _diagnostic_provider_health(self):
        try:
            provider_status = self.providers_health()
        except (OSError, RuntimeError, ValueError):
            realtime_asr_providers = _probe_realtime_providers(self.data_dir_path)
            provider_status = {
                "llm": {
                    "configured": False,
                    "provider": "invalid_config",
                    "model": "not_called",
                    "api_style": "invalid_config",
                },
                "asr": {
                    "file_asr_available": batch_transcribe.inspect_file_asr(self.data_dir_path)[0],
                    "realtime_asr_available": bool(realtime_asr_providers),
                },
            }
        return provider_status

    def _diagnostic_slo_metrics(self):
        slo_stage_metrics: list[dict[str, Any]] = []
        for meeting_report in self._current_realtime_slo_reports()["meetings"].values():
            for lane_name, lane_report in meeting_report["lanes"].items():
                metrics = lane_report["metrics"]
                slo_stage_metrics.append(
                    {
                        "stage": f"realtime_ai_{lane_name}",
                        "sample_count": lane_report["count"],
                        "missing_trace_count": lane_report["missing_trace_count"],
                        "cancelled_count": lane_report["cancelled_count"],
                        "retry_count": lane_report["retry_count"],
                        "final_to_first_token_p95_ms": metrics["final_to_first_token_ms"]["p95_ms"],
                        "final_to_event_p95_ms": metrics["final_to_event_emitted_ms"]["p95_ms"],
                        "queue_wait_p95_ms": metrics["queue_wait_ms"]["p95_ms"],
                        "provider_ttft_p95_ms": metrics["provider_ttft_ms"]["p95_ms"],
                        "provider_total_p95_ms": metrics["provider_total_ms"]["p95_ms"],
                        "event_to_ui_p95_ms": metrics["event_to_ui_ms"]["p95_ms"],
                    }
                )
        return slo_stage_metrics

    def _diagnostic_snapshot(self, provider_status, latency_metrics, slo_stage_metrics):
        llm_status = dict(provider_status.get("llm") or {})
        asr_status = dict(provider_status.get("asr") or {})
        snapshot = {
            "version": {
                "app_version": self.app.version,
                "architecture": platform.machine(),
                "os": platform.system(),
            },
            "config_summary": {
                "app_mode": "desktop_local" if self.local_api_token else "local_web",
                "language": "zh-CN",
                "network_mode": "local_audio_remote_llm_only",
                "recording_enabled": True,
                "provider_mode": "openai_compatible" if llm_status.get("configured") else "not_configured",
            },
            "provider_capabilities": {
                "llm": {
                    "kind": "llm",
                    "provider": llm_status.get("provider"),
                    "model": llm_status.get("model"),
                    "protocol": llm_status.get("api_style"),
                    "configured": bool(llm_status.get("configured")),
                    "supports_streaming": bool(llm_status.get("configured")),
                },
                "realtime_asr": {
                    "kind": "realtime_asr",
                    "provider": "local_funasr",
                    "available": bool(asr_status.get("realtime_asr_available")),
                    "supports_realtime": bool(asr_status.get("realtime_asr_available")),
                    "mode": "local",
                },
                "file_asr": {
                    "kind": "file_asr",
                    "provider": asr_status.get("file_provider", "unavailable"),
                    "available": bool(asr_status.get("file_asr_available")),
                    "supports_file_asr": bool(asr_status.get("file_asr_available")),
                    "mode": "local",
                },
            },
            "stage_metrics": [
                {"stage": "asr", **latency_metrics("asr_latency")},
                {"stage": "llm", **latency_metrics("llm_latency")},
                *slo_stage_metrics,
            ],
            "errors": [],
        }
        return snapshot
