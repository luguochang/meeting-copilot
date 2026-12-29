"""OpenAI-compatible Chat Completions, including DeepSeek and local Ollama gateways."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .base import Json

if TYPE_CHECKING:
    from ..config import LlmConfig


def _is_deepseek_provider(config: LlmConfig) -> bool:
    """Return whether a config targets DeepSeek's OpenAI-compatible wire format.

    DeepSeek's Chat Completions API uses ``max_tokens`` rather than the newer
    OpenAI ``max_completion_tokens`` field.  The provider label is checked as
    well as the hostname so a private relay can opt into the same contract
    without exposing or rewriting its URL.
    """

    label = str(config.provider_label or "").strip().lower()
    if label == "deepseek":
        return True
    host = str(urlsplit(config.base_url).hostname or "").strip().lower().rstrip(".")
    return host == "deepseek.com" or host.endswith(".deepseek.com")


class ChatCompletionsAdapter:
    api_style = "chat_completions"

    def token_limit(self, config: LlmConfig, limit: int) -> dict[str, int]:
        field = "max_tokens" if _is_deepseek_provider(config) else "max_completion_tokens"
        return {field: int(limit)}

    def reasoning_options(self, config: LlmConfig) -> Json:
        # Keep short DeepSeek requests from spending their budget on implicit reasoning.
        if _is_deepseek_provider(config):
            return {"thinking": {"type": "disabled"}}
        return {}

    def encode_request(self, url: str, body: Json) -> tuple[str, Json]:
        return url, body

    def decode_response(self, payload: Json) -> Json:
        return payload
