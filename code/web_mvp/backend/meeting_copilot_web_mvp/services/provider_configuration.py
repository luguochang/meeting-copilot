from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import llm_service

from ..schemas.settings import WebProviderConfigRequest
from .app_constants import _log


class WebProviderConfigurationMixin:
    def put_web_provider_config(self, payload: WebProviderConfigRequest) -> dict[str, Any]:
        store = getattr(self.app.state, "web_provider_config_store", None)
        if store is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "web_provider_storage_unavailable",
                    "message": "当前运行实例没有可用的本地 AI 配置目录",
                },
            )
        current = llm_service.LlmConfig.from_env()
        supplied_key = payload.api_key.get_secret_value().strip() if payload.api_key is not None else ""
        api_key, stored = self._resolve_web_provider_key(store, supplied_key, current, payload)
        metadata = self._apply_web_provider_configuration(payload, stored, api_key, store)
        if payload.realtime_coach_enabled is not None:
            self._set_realtime_coach_enabled(payload.realtime_coach_enabled)
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.resume()
        return {**self._web_provider_config_response(), **metadata, "command_status": "ok"}

    def _resolve_web_provider_key(self, store, supplied_key, current, payload):
        try:
            stored = store.load()
        except (OSError, ValueError) as exc:
            # A previous version could persist provider metadata without the
            # secret. An explicit replacement key is sufficient to repair that
            # record; callers that omit a key still receive the actionable
            # validation error instead of silently falling back to an invalid
            # stored record.
            if supplied_key:
                stored = None
            else:
                raise HTTPException(
                    status_code=422,
                    detail={"error": "invalid_provider_config", "message": "本地 AI 配置无效，请重新保存"},
                ) from exc
        api_key = supplied_key
        if not api_key:
            if stored is not None:
                saved_url, saved_key = stored["base_url"], stored["api_key"]
            elif current is not None:
                saved_url, saved_key = current.base_url, current.api_key
            else:
                raise HTTPException(
                    status_code=422,
                    detail={"error": "api_key_required", "message": "请输入 API Key"},
                )
            if not llm_service.same_provider_origin(saved_url, payload.base_url):
                raise HTTPException(
                    status_code=422,
                    detail={
                        "error": "api_key_required_for_new_origin",
                        "message": "服务地址已更换，请输入新服务的 API Key",
                    },
                )
            api_key = saved_key
        return api_key, stored

    def _save_web_provider_configuration(self, store, config):
        store.save(
            {
                "base_url": config.base_url,
                "api_key": config.api_key,
                "model": config.model,
                "realtime_model": (
                    config.realtime_model
                    if config.realtime_model_source != llm_service.REALTIME_MODEL_SOURCE_FALLBACK
                    else None
                ),
                "realtime_model_source": config.realtime_model_source,
                "correction_model": (
                    config.correction_model
                    if config.correction_model_source != llm_service.CORRECTION_MODEL_SOURCE_FALLBACK
                    else None
                ),
                "correction_model_source": config.correction_model_source,
                "provider_label": config.provider_label,
                "api_style": config.api_style,
            }
        )
        self.app.state.web_provider_config_error = None

    def _apply_web_provider_configuration(self, payload, stored, api_key, store):
        try:
            # Legacy clients omit correction_model. Only a matching origin may
            # provide defaults, and an explicit null always requests the main model.
            if stored is not None and not llm_service.same_provider_origin(stored["base_url"], payload.base_url):
                stored = None
            correction_model = payload.correction_model
            if stored is not None and "correction_model" not in payload.model_fields_set:
                correction_model = stored.get("correction_model") or None
            metadata = llm_service.configure_runtime(
                base_url=payload.base_url,
                api_key=api_key,
                model=payload.model,
                realtime_model=payload.realtime_model,
                correction_model=correction_model,
                provider_label=payload.provider_label,
                api_style=payload.api_style,
            )
            config = llm_service.LlmConfig.from_env()
            if config is None:
                raise ValueError("provider runtime was not configured")
            self._save_web_provider_configuration(store, config)
        except (OSError, TypeError, ValueError) as exc:
            _log.warning(
                "provider.web_config.save_failed",
                error_type=type(exc).__name__,
            )
            raise HTTPException(
                status_code=422,
                detail={"error": "invalid_provider_config", "message": "AI 配置保存失败，请检查地址、模型和密钥"},
            ) from None
        return metadata
