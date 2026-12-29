"""Process-local model configuration. Never persist or log an unredacted runtime payload."""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from ..logging_config import get_logger
from .adapters import _validated_api_style
from .validation import _gateway_host, _safe_audit_value, _validated_base_url, _validated_model_name


_log = get_logger("meeting_copilot_web_mvp.llm_service")
REPO_ENV_FILE = Path(__file__).resolve().parents[5] / ".env"
_PROVIDER_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_RUNTIME_CONFIG_LOCK = threading.RLock()
_RUNTIME_CONFIG_PAYLOAD: dict[str, Any] | None = None
_RUNTIME_CONFIG_GENERATION = 0
REALTIME_MODEL_ENV = "LLM_GATEWAY_REALTIME_MODEL"
REALTIME_MODEL_SOURCE_ENV = "llm_gateway_realtime_model"
REALTIME_MODEL_SOURCE_RUNTIME = "runtime_realtime_model"
REALTIME_MODEL_SOURCE_DIRECT = "direct_realtime_model"
REALTIME_MODEL_SOURCE_FALLBACK = "general_model_fallback"
REALTIME_MODEL_INHERITED_WARNING = "realtime_model_inherits_general_model"
_REALTIME_MODEL_SOURCES = frozenset(
    {
        REALTIME_MODEL_SOURCE_ENV,
        REALTIME_MODEL_SOURCE_RUNTIME,
        REALTIME_MODEL_SOURCE_DIRECT,
        REALTIME_MODEL_SOURCE_FALLBACK,
    }
)
_REALTIME_MODEL_WARNING_LOCK = threading.Lock()
_REALTIME_MODEL_WARNING_FINGERPRINTS: set[tuple[int, str, str, str]] = set()
CORRECTION_MODEL_ENV = "LLM_GATEWAY_CORRECTION_MODEL"
CORRECTION_MODEL_SOURCE_ENV = "llm_gateway_correction_model"
CORRECTION_MODEL_SOURCE_RUNTIME = "runtime_correction_model"
CORRECTION_MODEL_SOURCE_DIRECT = "direct_correction_model"
CORRECTION_MODEL_SOURCE_FALLBACK = "general_model_fallback"
CORRECTION_MODEL_INHERITED_WARNING = "correction_model_inherits_general_model"
_CORRECTION_MODEL_SOURCES = frozenset(
    {
        CORRECTION_MODEL_SOURCE_ENV,
        CORRECTION_MODEL_SOURCE_RUNTIME,
        CORRECTION_MODEL_SOURCE_DIRECT,
        CORRECTION_MODEL_SOURCE_FALLBACK,
    }
)


@dataclass(repr=False)
class LlmConfig:
    base_url: str
    api_key: str
    model: str
    realtime_model: str | None = None
    realtime_model_source: str | None = None
    correction_model: str | None = None
    correction_model_source: str | None = None
    timeout_seconds: float = 60.0
    provider_label: str = "openai_compatible_gateway"
    is_mock: bool = False
    max_retries: int = 2
    api_style: str = "chat_completions"

    def __post_init__(self) -> None:
        realtime_model_was_explicit = bool(str(self.realtime_model or "").strip())
        correction_model_was_explicit = bool(str(self.correction_model or "").strip())
        self.base_url = _validated_base_url(self.base_url)
        self.api_style = _validated_api_style(self.api_style)
        self.model = _validated_model_name(self.model)
        self.realtime_model = _validated_model_name(self.realtime_model or self.model)
        source = str(self.realtime_model_source or "").strip() or (
            REALTIME_MODEL_SOURCE_DIRECT
            if realtime_model_was_explicit
            else REALTIME_MODEL_SOURCE_FALLBACK
        )
        if source not in _REALTIME_MODEL_SOURCES:
            raise ValueError("LLM realtime_model_source is unsupported")
        if source == REALTIME_MODEL_SOURCE_FALLBACK:
            self.realtime_model = self.model
        elif not realtime_model_was_explicit:
            raise ValueError("explicit LLM realtime model is missing")
        self.realtime_model_source = source
        self.correction_model = _validated_model_name(self.correction_model or self.model)
        correction_source = str(self.correction_model_source or "").strip() or (
            CORRECTION_MODEL_SOURCE_DIRECT
            if correction_model_was_explicit
            else CORRECTION_MODEL_SOURCE_FALLBACK
        )
        if correction_source not in _CORRECTION_MODEL_SOURCES:
            raise ValueError("LLM correction_model_source is unsupported")
        if correction_source == CORRECTION_MODEL_SOURCE_FALLBACK:
            self.correction_model = self.model
        elif not correction_model_was_explicit:
            raise ValueError("explicit LLM correction model is missing")
        self.correction_model_source = correction_source

    def __repr__(self) -> str:
        return (
            "LlmConfig("
            f"gateway_host={_gateway_host(self.base_url)!r}, "
            "api_key='<redacted>', "
            f"model={self.model!r}, "
            f"realtime_model={self.realtime_model!r}, "
            f"realtime_model_source={self.realtime_model_source!r}, "
            f"correction_model={self.correction_model!r}, "
            f"correction_model_source={self.correction_model_source!r}, "
            f"timeout_seconds={self.timeout_seconds!r}, "
            f"provider_label={self.provider_label!r}, "
            f"is_mock={self.is_mock!r}, "
            f"api_style={self.api_style!r}"
            ")"
        )

    @classmethod
    def from_env(cls) -> "LlmConfig | None":
        """Return the desktop runtime override, process env config, or None."""
        with _RUNTIME_CONFIG_LOCK:
            runtime_payload = dict(_RUNTIME_CONFIG_PAYLOAD) if _RUNTIME_CONFIG_PAYLOAD else None
        if runtime_payload is not None:
            return cls(**runtime_payload)
        if _env_bool(os.environ.get("MEETING_COPILOT_DESKTOP_RUNTIME"), default=False):
            return None
        base = os.environ.get("LLM_GATEWAY_BASE_URL")
        key = os.environ.get("LLM_GATEWAY_API_KEY")
        if not base or not key:
            load_dotenv(REPO_ENV_FILE, override=False)
            base = os.environ.get("LLM_GATEWAY_BASE_URL")
            key = os.environ.get("LLM_GATEWAY_API_KEY")
        if not base or not key:
            return None
        model = os.environ.get("LLM_GATEWAY_MODEL", "gpt-5.5")
        realtime_model = os.environ.get(REALTIME_MODEL_ENV)
        correction_model = os.environ.get(CORRECTION_MODEL_ENV)
        return cls(
            base_url=base.rstrip("/"),
            api_key=key,
            model=model,
            realtime_model=realtime_model,
            realtime_model_source=(
                REALTIME_MODEL_SOURCE_ENV
                if str(realtime_model or "").strip()
                else REALTIME_MODEL_SOURCE_FALLBACK
            ),
            correction_model=correction_model,
            correction_model_source=(
                CORRECTION_MODEL_SOURCE_ENV
                if str(correction_model or "").strip()
                else CORRECTION_MODEL_SOURCE_FALLBACK
            ),
            timeout_seconds=float(os.environ.get("LLM_GATEWAY_TIMEOUT_SECONDS", "60")),
            provider_label=os.environ.get("LLM_GATEWAY_PROVIDER_LABEL", "openai_compatible_gateway"),
            is_mock=_env_bool(os.environ.get("LLM_GATEWAY_IS_MOCK"), default=False),
            api_style=os.environ.get("LLM_GATEWAY_API_STYLE", "chat_completions"),
        )


def configure_runtime(
    *,
    base_url: str,
    api_key: str,
    model: str,
    realtime_model: str | None = None,
    realtime_model_source: str | None = None,
    correction_model: str | None = None,
    correction_model_source: str | None = None,
    provider_label: str = "openai_compatible_gateway",
    api_style: str = "chat_completions",
) -> dict[str, Any]:
    """Install a process-local provider config without persisting its secret."""
    config = LlmConfig(
        base_url=base_url,
        api_key=api_key,
        model=model,
        realtime_model=realtime_model,
        realtime_model_source=realtime_model_source
        or (
            REALTIME_MODEL_SOURCE_RUNTIME
            if str(realtime_model or "").strip()
            else REALTIME_MODEL_SOURCE_FALLBACK
        ),
        correction_model=correction_model,
        correction_model_source=correction_model_source
        or (
            CORRECTION_MODEL_SOURCE_RUNTIME
            if str(correction_model or "").strip()
            else CORRECTION_MODEL_SOURCE_FALLBACK
        ),
        provider_label=provider_label,
        is_mock=False,
        api_style=api_style,
    )
    payload = {
        "base_url": config.base_url,
        "api_key": config.api_key,
        "model": config.model,
        "realtime_model": config.realtime_model,
        "realtime_model_source": config.realtime_model_source,
        "correction_model": config.correction_model,
        "correction_model_source": config.correction_model_source,
        "timeout_seconds": config.timeout_seconds,
        "provider_label": config.provider_label,
        "is_mock": False,
        "max_retries": config.max_retries,
        "api_style": config.api_style,
    }
    with _RUNTIME_CONFIG_LOCK:
        global _RUNTIME_CONFIG_GENERATION, _RUNTIME_CONFIG_PAYLOAD
        _RUNTIME_CONFIG_PAYLOAD = payload
        _RUNTIME_CONFIG_GENERATION += 1
    return provider_metadata(config)


def clear_runtime_config() -> None:
    """Remove only the process-local override; environment config remains intact."""
    with _RUNTIME_CONFIG_LOCK:
        global _RUNTIME_CONFIG_GENERATION, _RUNTIME_CONFIG_PAYLOAD
        _RUNTIME_CONFIG_PAYLOAD = None
        _RUNTIME_CONFIG_GENERATION += 1


def runtime_configured() -> bool:
    with _RUNTIME_CONFIG_LOCK:
        return _RUNTIME_CONFIG_PAYLOAD is not None


def runtime_config_generation() -> int:
    with _RUNTIME_CONFIG_LOCK:
        return _RUNTIME_CONFIG_GENERATION


def _env_bool(value: str | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def provider_metadata(config: LlmConfig | None) -> dict[str, Any]:
    """Return non-secret LLM provider metadata for API responses and acceptance reports."""
    if config is None:
        return {
            "provider": "not_configured",
            "model": "not_called",
            "realtime_model": "not_called",
            "realtime_model_source": "not_configured",
            "realtime_model_explicit": False,
            "realtime_model_warning": None,
            "correction_model": "not_called",
            "correction_model_source": "not_configured",
            "correction_model_explicit": False,
            "correction_model_warning": None,
            "is_mock": False,
            "configured_from_env": False,
            "api_style": "not_configured",
        }
    provenance = realtime_model_provenance(config)
    correction_provenance = correction_model_provenance(config)
    return {
        "provider": provider_identifier(config),
        "model": config.model,
        "realtime_model": config.realtime_model,
        **provenance,
        "correction_model": config.correction_model,
        **correction_provenance,
        "is_mock": bool(config.is_mock),
        "configured_from_env": True,
        "api_style": config.api_style,
    }


def provider_identifier(config: LlmConfig) -> str:
    label = str(config.provider_label or "").strip()
    if _PROVIDER_LABEL_RE.fullmatch(label) and not label.lower().startswith(("http:", "https:")):
        return label
    return _gateway_host(config.base_url)


def realtime_model_provenance(config: LlmConfig) -> dict[str, Any]:
    """Describe realtime model selection without exposing credentials or content."""

    source = str(config.realtime_model_source or REALTIME_MODEL_SOURCE_FALLBACK)
    inherited = source == REALTIME_MODEL_SOURCE_FALLBACK
    return {
        "realtime_model_source": source,
        "realtime_model_explicit": not inherited,
        "realtime_model_warning": REALTIME_MODEL_INHERITED_WARNING if inherited else None,
    }


def _warn_if_realtime_model_is_inherited(config: LlmConfig) -> None:
    provenance = realtime_model_provenance(config)
    warning = provenance["realtime_model_warning"]
    if warning is None:
        return
    fingerprint = (
        runtime_config_generation(),
        provider_identifier(config),
        str(config.model),
        str(config.api_style),
    )
    with _REALTIME_MODEL_WARNING_LOCK:
        if fingerprint in _REALTIME_MODEL_WARNING_FINGERPRINTS:
            return
        _REALTIME_MODEL_WARNING_FINGERPRINTS.add(fingerprint)
    _log.warning(
        "llm.realtime_model.inherits_general_model",
        diagnostic_code=warning,
        provider=_safe_audit_value(provider_identifier(config), fallback="redacted_provider"),
        selected_model=_safe_audit_value(config.model, fallback="redacted_model"),
        realtime_model_source=provenance["realtime_model_source"],
    )


def realtime_config(config: LlmConfig) -> LlmConfig:
    """Return the same Provider credentials routed to the low-latency model."""

    _warn_if_realtime_model_is_inherited(config)
    return replace(
        config,
        model=str(config.realtime_model or config.model),
        realtime_model=str(config.realtime_model or config.model),
    )


def correction_config(config: LlmConfig) -> LlmConfig:
    """Route correction to its explicit model namespace or the general model.

    Correction deliberately does not inherit ``realtime_model``. This keeps a
    low-latency Pi model choice from silently changing transcript refinement.
    Credentials and upstream quota remain shared unless separately provisioned
    outside this process.
    """

    return replace(
        config,
        model=str(config.correction_model or config.model),
        correction_model=str(config.correction_model or config.model),
    )


def correction_model_provenance(config: LlmConfig) -> dict[str, Any]:
    source = str(config.correction_model_source or CORRECTION_MODEL_SOURCE_FALLBACK)
    inherited = source == CORRECTION_MODEL_SOURCE_FALLBACK
    return {
        "correction_model_source": source,
        "correction_model_explicit": not inherited,
        "correction_model_warning": (
            CORRECTION_MODEL_INHERITED_WARNING if inherited else None
        ),
    }
