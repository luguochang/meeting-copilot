"""Register trusted, process-local JSON wire formats without changing request orchestration."""

from __future__ import annotations

import re
from threading import Lock
from typing import TYPE_CHECKING, Any

from .base import LlmAdapterProtocol
from .chat_completions import ChatCompletionsAdapter
from .responses import ResponsesAdapter

if TYPE_CHECKING:
    from ..config import LlmConfig

__all__ = (
    "LlmAdapterProtocol", "ChatCompletionsAdapter", "ResponsesAdapter",
    "get_llm_adapter", "register_llm_adapter", "unregister_llm_adapter",
)

_lock = Lock()
_builtins = {adapter.api_style: adapter for adapter in (ChatCompletionsAdapter(), ResponsesAdapter())}
_adapters: dict[str, LlmAdapterProtocol] = dict(_builtins)


def register_llm_adapter(adapter: LlmAdapterProtocol) -> None:
    if not isinstance(adapter, LlmAdapterProtocol) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", adapter.api_style):
        raise ValueError("invalid LLM adapter")
    with _lock:
        if adapter.api_style in _adapters:
            raise ValueError("LLM adapter already registered")
        _adapters[adapter.api_style] = adapter


def unregister_llm_adapter(api_style: str) -> None:
    with _lock:
        if api_style in _builtins:
            raise ValueError("cannot remove built-in LLM adapter")
        _adapters.pop(api_style, None)


def get_llm_adapter(api_style: str) -> LlmAdapterProtocol:
    name = str(api_style or "").strip().lower()
    with _lock:
        adapter = _adapters.get(name)
    if adapter is None:
        raise ValueError("LLM api_style must be chat_completions or responses")
    return adapter


def _validated_api_style(value: str) -> str:
    return get_llm_adapter(value).api_style


def _completion_token_parameter(config: LlmConfig, limit: int) -> dict[str, int]:
    return get_llm_adapter(getattr(config, "api_style", "chat_completions")).token_limit(config, limit)


def _reasoning_compatibility_parameters(config: LlmConfig) -> dict[str, Any]:
    return get_llm_adapter(getattr(config, "api_style", "chat_completions")).reasoning_options(config)
