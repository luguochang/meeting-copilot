"""Wire protocol for a JSON model request. Transport owns headers, credentials and timeouts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from ..config import LlmConfig

Json = dict[str, Any]


@runtime_checkable
class LlmAdapterProtocol(Protocol):
    api_style: str

    def token_limit(self, config: LlmConfig, limit: int) -> dict[str, int]: ...
    def reasoning_options(self, config: LlmConfig) -> Json: ...
    def encode_request(self, url: str, body: Json) -> tuple[str, Json]: ...
    def decode_response(self, payload: Json) -> Json: ...
