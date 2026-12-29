"""Stable import and injection points for code predating the llm package.

New code should import the owning module directly. Only the two mutable
runtime values below must be read from config on every access.
"""
# ruff: noqa: F401
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from sys import modules as _modules
from types import ModuleType as _ModuleType
from typing import Any, Mapping, Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx
from dotenv import load_dotenv

from .logging_config import get_logger
from .provider_transport import provider_httpx_options
from .streaming_llm_provider import provider_idempotency_header_value
from .openai_protocol import chat_body_to_responses, responses_payload_to_chat, responses_url_for_chat_url
from .llm import config as _config
from .llm.adapters import _completion_token_parameter, _reasoning_compatibility_parameters, _validated_api_style
from .llm.adapters.chat_completions import _is_deepseek_provider
from .llm.approaches import (
    APPROACH_PROMPT_VERSION, APPROACH_MAX_PER_SESSION, APPROACH_CONFIDENCE_THRESHOLD,
    _APPROACH_SYSTEM_PROMPT, build_approach_cards,
)
from .llm.audit import provider_audit_metadata, provider_error_payload
from .llm.config import (
    LlmConfig, REPO_ENV_FILE, _log, _PROVIDER_LABEL_RE, _RUNTIME_CONFIG_LOCK,
    REALTIME_MODEL_ENV, REALTIME_MODEL_SOURCE_ENV, REALTIME_MODEL_SOURCE_RUNTIME,
    REALTIME_MODEL_SOURCE_DIRECT, REALTIME_MODEL_SOURCE_FALLBACK, REALTIME_MODEL_INHERITED_WARNING,
    _REALTIME_MODEL_SOURCES, _REALTIME_MODEL_WARNING_LOCK, _REALTIME_MODEL_WARNING_FINGERPRINTS,
    CORRECTION_MODEL_ENV, CORRECTION_MODEL_SOURCE_ENV, CORRECTION_MODEL_SOURCE_RUNTIME,
    CORRECTION_MODEL_SOURCE_DIRECT, CORRECTION_MODEL_SOURCE_FALLBACK, CORRECTION_MODEL_INHERITED_WARNING,
    _CORRECTION_MODEL_SOURCES, configure_runtime, clear_runtime_config, runtime_configured,
    runtime_config_generation, _env_bool, provider_metadata, provider_identifier,
    realtime_model_provenance, _warn_if_realtime_model_is_inherited, realtime_config,
    correction_config, correction_model_provenance,
)
from .llm.errors import (
    _SAFE_PROVIDER_ERROR_CODES, LlmProviderHttpError, LlmProviderTransportError,
    provider_failure_message, _provider_timeout_origin, _response_status, _response_payload,
    _require_success_payload, _provider_error_category, _provider_error_code, _safe_provider_error_code,
)
from .llm.execution import _strip_json_fences, _call_with_retry
from .llm.minutes import (
    MINUTES_PROMPT_VERSION, _MINUTES_SYSTEM_PROMPT, _plain_minutes_text, _minutes_string_list,
    _normalize_minutes_payload, _escape_minutes_markdown, _minutes_to_markdown,
    build_minutes_json, build_minutes, build_minutes_artifact,
)
from .llm.probe import (
    _PROVIDER_PROBE_TOOL_NAME, _PROVIDER_PROBE_KIND, _probe_usage, probe_text_gateway,
    probe_gateway, _provider_probe_timeout_seconds, _provider_probe_reasoning_effort,
)
from .llm.suggestions import (
    PROMPT_VERSION, _SYSTEM_PROMPT, execute_candidate, _single_segment_transcript_correction,
    build_enabled_execution_runs,
)
from .llm.transport import (
    LlmClient, AsyncLlmClient, ProviderAbortHandle, HttpxLlmClient, AsyncHttpxLlmClient,
    _provider_post, _provider_post_async, _configured_httpx_client,
)
from .llm.validation import (
    _AUDIT_VALUE_RE, _safe_audit_value, _validated_base_url, same_provider_origin,
    _validated_model_name, _gateway_host, gateway_base_url_kind,
)


_runtime_fields = frozenset({"_RUNTIME_CONFIG_PAYLOAD", "_RUNTIME_CONFIG_GENERATION"})


def __getattr__(name: str):
    if name in _runtime_fields:
        return getattr(_config, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class _LlmFacade(_ModuleType):
    """Keep historical patches visible to modules that imported the same reference."""

    def __setattr__(self, name, value):
        if name in _runtime_fields:
            setattr(_config, name, value)
            return
        if name in self.__dict__ and not name.startswith("__"):
            original = self.__dict__[name]
            for module in _components:
                if name in vars(module) and vars(module)[name] is original:
                    setattr(module, name, value)
        super().__setattr__(name, value)


_components = tuple(
    module for key, module in tuple(_modules.items())
    if key.startswith(f"{__package__}.llm.") and module is not None
)
_modules[__name__].__class__ = _LlmFacade
