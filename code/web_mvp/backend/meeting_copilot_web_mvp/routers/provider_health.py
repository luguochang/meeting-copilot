from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from meeting_copilot_web_mvp import capability_status, llm_service, provider_config_runtime

from ..services.app_constants import REALTIME_PROVIDER_CIRCUIT_SCOPES
from ..services.copilot_settings import coach_available, coach_requested, experimental_pi_visible, legacy_runtime
from ..services.provider_policy import _realtime_provider_identity


class ProviderHealthMixin:
    def provider_status(self) -> dict[str, Any]:
        llm_config = llm_service.LlmConfig.from_env()
        runtime_status = provider_config_runtime.get_status(llm_config).to_dict()
        circuit = self.realtime_provider_circuit.snapshot(_realtime_provider_identity(llm_config)).to_dict()
        probe_ready = runtime_status.get("realtime_ready")
        circuit_open = circuit.get("state") != "closed"
        runtime_status["realtime_probe_ready"] = probe_ready
        runtime_status["realtime_ready"] = (
            bool(probe_ready) and not circuit_open if probe_ready is not None else probe_ready
        )
        runtime_status["realtime_readiness_reason"] = (
            str(circuit.get("reason") or "realtime_provider_unavailable")
            if circuit_open
            else "probe_ready"
            if probe_ready is True
            else "probe_not_ready"
        )
        lane_circuits = {
            scope: self.realtime_provider_circuits[scope]
            .snapshot(_realtime_provider_identity(llm_config, scope=scope))
            .to_dict()
            for scope in REALTIME_PROVIDER_CIRCUIT_SCOPES
        }
        legacy = legacy_runtime()
        enabled = coach_available() and coach_requested(self)
        return {
            **runtime_status,
            "text_probe_status": self._text_probe_status(llm_config),
            "realtime_circuit": circuit,
            "provider_lanes": capability_status.provider_lane_status(
                llm_config,
                runtime_status,
                lane_circuits,
                self.provider_lane_registry,
                pi_enabled=legacy and enabled,
                correction_enabled=bool(self._current_settings()["asr"]["l2_correction_enabled"]),
                snapshots=self.pipeline_traces.slo_snapshots(),
            ),
        }

    def _web_provider_config_response(self, *, errors: list[str] | None = None) -> dict[str, Any]:
        config = llm_service.LlmConfig.from_env()
        provider_meta = llm_service.provider_metadata(config)
        runtime_status = provider_config_runtime.get_status(config).to_dict()
        response_errors = list(errors or [])
        requested = coach_requested(self)
        configured_error = getattr(self.app.state, "web_provider_config_error", None)
        if configured_error:
            response_errors.append(configured_error)
        return {
            "command_status": "error" if response_errors else "ok",
            "configured": config is not None,
            "config_source": ("web" if llm_service.runtime_configured() else "environment") if config else "none",
            "experimental_pi_visible": experimental_pi_visible(),
            "realtime_coach_runtime": "pi_legacy" if legacy_runtime() else "python",
            "realtime_coach_requested": requested,
            "realtime_coach_enabled": requested and coach_available(),
            "api_key_present": config is not None,
            "base_url": config.base_url if config is not None else None,
            "model": config.model if config is not None else None,
            "realtime_model": config.realtime_model if config is not None else None,
            "realtime_model_source": provider_meta["realtime_model_source"],
            "realtime_model_explicit": provider_meta["realtime_model_explicit"],
            "realtime_model_warning": provider_meta["realtime_model_warning"],
            "correction_model": config.correction_model if config is not None else None,
            "correction_model_source": provider_meta["correction_model_source"],
            "correction_model_explicit": provider_meta["correction_model_explicit"],
            "correction_model_warning": provider_meta["correction_model_warning"],
            "api_style": config.api_style if config is not None else None,
            "provider_label": (
                llm_service.provider_identifier(config) if config is not None else "openai_compatible_gateway"
            ),
            "runtime_synced": bool(runtime_status.get("runtime_synced")),
            "probe_status": runtime_status.get("probe_status", "not_run"),
            "errors": response_errors,
        }

    def get_web_provider_config(self) -> dict[str, Any]:
        """Return Web-local provider metadata without ever returning the API key."""

        return self._web_provider_config_response()

    def delete_web_provider_config(self) -> dict[str, Any]:
        store = getattr(self.app.state, "web_provider_config_store", None)
        if store is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "web_provider_storage_unavailable",
                    "message": "当前运行实例没有可用的本地 AI 配置目录",
                },
            )
        try:
            store.clear()
            llm_service.clear_runtime_config()
            self.app.state.web_provider_config_error = None
        except (OSError, ValueError):
            raise HTTPException(
                status_code=500,
                detail={"error": "provider_config_clear_failed", "message": "AI 配置移除失败"},
            ) from None
        return self._web_provider_config_response()

    def register_provider_health(self, router: APIRouter) -> None:
        router.get("/providers/status")(self.provider_status)
        router.get("/providers/config")(self.get_web_provider_config)
        router.put("/providers/config")(self.put_web_provider_config)
        router.delete("/providers/config")(self.delete_web_provider_config)
        router.get("/providers/health")(self.providers_health)
        router.get("/v2/diagnostics/bundle")(self.export_diagnostic_bundle)
