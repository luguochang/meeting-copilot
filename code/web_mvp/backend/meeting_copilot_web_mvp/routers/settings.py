from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import ValidationError

from meeting_copilot_web_mvp import llm_service, provider_config_runtime
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller
from meeting_copilot_web_mvp.pi_coach_runtime import configured_coach_runtime

from ..schemas.settings import DesktopProviderConfigRequest, FeatureSwitchPatch, SettingsPayload
from ..services.runtime_policy import _coach_enabled_by_environment


class SettingsMixin:
    def _require_authenticated_desktop_runtime(self) -> None:
        if (
            not bool(self.app.state.local_api_auth.get("enabled"))
            or os.environ.get("MEETING_COPILOT_DESKTOP_RUNTIME") != "1"
        ):
            raise HTTPException(
                status_code=403,
                detail={
                    "error": "desktop_runtime_required",
                    "message": "AI 配置只能由已认证的桌面客户端修改",
                },
            )

    def get_desktop_provider_config(self) -> dict[str, Any]:
        self._require_authenticated_desktop_runtime()
        config = llm_service.LlmConfig.from_env()
        runtime_status = provider_config_runtime.get_status(config).to_dict()
        return {
            **runtime_status,
            "runtime_override": llm_service.runtime_configured(),
            **llm_service.provider_metadata(config),
        }

    def put_desktop_provider_config(
        self,
        payload: DesktopProviderConfigRequest,
    ) -> dict[str, Any]:
        self._require_authenticated_desktop_runtime()
        try:
            metadata = llm_service.configure_runtime(
                base_url=payload.base_url,
                api_key=payload.api_key.get_secret_value(),
                model=payload.model,
                realtime_model=payload.realtime_model,
                realtime_model_source=payload.realtime_model_source,
                correction_model=payload.correction_model,
                correction_model_source=payload.correction_model_source,
                provider_label=payload.provider_label,
                api_style=payload.api_style,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_provider_config", "message": str(exc)},
            ) from None
        runtime_status = provider_config_runtime.get_status().to_dict()
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.resume()
        return {
            **runtime_status,
            "runtime_override": True,
            **metadata,
        }

    def delete_desktop_provider_config(self) -> dict[str, Any]:
        self._require_authenticated_desktop_runtime()
        llm_service.clear_runtime_config()
        config = llm_service.LlmConfig.from_env()
        runtime_status = provider_config_runtime.get_status(config).to_dict()
        return {
            **runtime_status,
            "runtime_override": False,
            **llm_service.provider_metadata(config),
        }

    def degradation_reset(self) -> dict[str, Any]:
        get_degradation_controller().reset()
        return get_degradation_controller().to_status_dict()

    def get_cost_stats(self) -> dict[str, Any]:
        return self._cost_stats()

    def get_settings(self) -> dict[str, Any]:
        return self._current_settings()

    def get_pi_coach_settings(self) -> dict[str, bool]:
        available = configured_coach_runtime() == "pi" and _coach_enabled_by_environment()
        return {"available": available, "enabled": available and self._realtime_coach_enabled()}

    def patch_pi_coach_settings(self, payload: FeatureSwitchPatch) -> dict[str, bool]:
        with self.settings_write_lock:
            settings = self._current_settings()
            settings["suggestions"]["pi_coach_enabled"] = payload.enabled
            self.settings_usage_repo.replace_settings(settings)
        return self.get_pi_coach_settings()

    def get_llm_correction_settings(self) -> dict[str, bool]:
        return {"enabled": self._current_settings()["asr"]["l2_correction_enabled"]}

    def patch_llm_correction_settings(self, payload: FeatureSwitchPatch) -> dict[str, bool]:
        with self.settings_write_lock:
            settings = self._current_settings()
            settings["asr"]["l2_correction_enabled"] = payload.enabled
            self.settings_usage_repo.replace_settings(settings)
        return {"enabled": payload.enabled}

    def patch_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            validated = SettingsPayload.model_validate(payload)
        except ValidationError:
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "invalid_settings",
                    "message": "Settings payload does not match the strict non-sensitive schema",
                },
            ) from None
        settings = validated.model_dump(mode="json")
        with self.settings_write_lock:
            if "pi_coach_enabled" not in validated.suggestions.model_fields_set:
                settings["suggestions"]["pi_coach_enabled"] = self._current_settings()["suggestions"][
                    "pi_coach_enabled"
                ]
            self.settings_usage_repo.replace_settings(settings)
        return settings

    def register_settings(self, router: APIRouter) -> None:
        router.get("/desktop/provider/config")(self.get_desktop_provider_config)
        router.put("/desktop/provider/config")(self.put_desktop_provider_config)
        router.delete("/desktop/provider/config")(self.delete_desktop_provider_config)
        router.post("/degradation/reset")(self.degradation_reset)
        router.get("/settings/cost-stats")(self.get_cost_stats)
        router.get("/settings")(self.get_settings)
        router.get("/settings/pi-coach")(self.get_pi_coach_settings)
        router.patch("/settings/pi-coach")(self.patch_pi_coach_settings)
        router.get("/settings/llm-correction")(self.get_llm_correction_settings)
        router.patch("/settings/llm-correction")(self.patch_llm_correction_settings)
        router.patch("/settings")(self.patch_settings)
