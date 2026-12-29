"""Synchronous and cancellable asynchronous JSON requests through a shared adapter registry."""

from __future__ import annotations

import asyncio
from typing import Any, Mapping, Protocol

import httpx

from ..provider_transport import provider_httpx_options
from .adapters import LlmAdapterProtocol, _validated_api_style, get_llm_adapter
from .config import LlmConfig
from .errors import (
    LlmProviderTransportError, _provider_timeout_origin, _require_success_payload, _response_payload,
)


class LlmClient(Protocol):
    """Minimal HTTP client protocol so tests can inject a fake."""

    def post_json(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        timeout: float,
    ) -> dict[str, Any]: ...


class ProviderAbortHandle:
    """Transport-level cancellation state for a single Provider attempt.

    ``abort_requested`` is only local intent.  ``abort_acknowledged`` is set
    after the bound request task has unwound its HTTP context, so callers can
    keep a shared Provider lease until the underlying socket/stream is no
    longer active.  This deliberately does not claim that a remote gateway
    stopped billing or inference; it only establishes a safe local boundary.
    """

    def __init__(self) -> None:
        self._requested = False
        self._acknowledged = False
        self._reason: str | None = None
        self._ack_event = asyncio.Event()
        self._task: asyncio.Task[Any] | None = None

    @property
    def abort_requested(self) -> bool:
        return self._requested

    @property
    def abort_acknowledged(self) -> bool:
        return self._acknowledged

    @property
    def reason(self) -> str | None:
        return self._reason

    def bind_current_task(self) -> None:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("ProviderAbortHandle requires an active asyncio task")
        self._task = task
        if self._requested and not task.done():
            task.cancel()

    def request_abort(self, reason: str = "deadline") -> None:
        self._requested = True
        self._reason = str(reason or "deadline")[:64]
        task = self._task
        current = asyncio.current_task()
        if task is not None and task is not current and not task.done():
            task.cancel()

    def acknowledge_abort(self) -> None:
        self._acknowledged = True
        self._ack_event.set()

    async def abort(self, reason: str = "deadline", *, timeout: float | None = None) -> bool:
        self.request_abort(reason)
        return await self.wait_abort_ack(timeout=timeout)

    async def wait_abort_ack(self, *, timeout: float | None = None) -> bool:
        if not self._acknowledged:
            if timeout is None:
                await self._ack_event.wait()
            else:
                try:
                    async with asyncio.timeout(max(0.001, float(timeout))):
                        await self._ack_event.wait()
                except TimeoutError:
                    return False
        return self._acknowledged


class AsyncLlmClient(Protocol):
    async def post_json(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        timeout: float,
        *,
        abort: ProviderAbortHandle | None = None,
    ) -> dict[str, Any]: ...


def _decode_payload(adapter: LlmAdapterProtocol, response: Any) -> dict[str, Any]:
    payload = _require_success_payload(response, _response_payload(response), api_style=adapter.api_style)
    return adapter.decode_response(payload)


class HttpxLlmClient:
    """OpenAI-compatible client using an explicitly selected API style."""

    def __init__(self, *, api_style: str = "chat_completions") -> None:
        self.api_style = _validated_api_style(api_style)

    def post_json(self, url, headers, body, timeout):
        with httpx.Client(timeout=timeout, **provider_httpx_options()) as client:
            adapter = get_llm_adapter(self.api_style)
            request_url, request_body = adapter.encode_request(url, body)
            response = _provider_post(client, request_url, headers, request_body)
            return _decode_payload(adapter, response)


class AsyncHttpxLlmClient:
    """OpenAI-compatible JSON client with transport-native local cancellation.

    The production app injects its lifespan-scoped ``httpx.AsyncClient``.  A
    caller that owns this client may close it explicitly; injected clients are
    never closed here.  When cancellation is requested, the bound task is
    cancelled and the request context acknowledges only after it has unwound.
    """

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        api_style: str = "chat_completions",
    ) -> None:
        self.api_style = _validated_api_style(api_style)
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(**provider_httpx_options())

    async def aclose(self) -> None:
        if self._owns_client and not self._client.is_closed:
            await self._client.aclose()

    async def post_json(
        self,
        url: str,
        headers: dict[str, str],
        body: dict[str, Any],
        timeout: float,
        *,
        abort: ProviderAbortHandle | None = None,
    ) -> dict[str, Any]:
        handle = abort or ProviderAbortHandle()
        handle.bind_current_task()
        try:
            adapter = get_llm_adapter(self.api_style)
            request_url, request_body = adapter.encode_request(url, body)
            response = await _provider_post_async(self._client, request_url, headers, request_body, timeout)
            return _decode_payload(adapter, response)
        except asyncio.CancelledError:
            # The response context is no longer usable after cancellation. The
            # ACK is local transport completion, not a remote billing claim.
            handle.acknowledge_abort()
            raise
        finally:
            if handle.abort_requested and not handle.abort_acknowledged:
                handle.acknowledge_abort()


def _provider_post(
    client: httpx.Client,
    url: str,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
) -> Any:
    try:
        return client.post(url, headers=headers, json=body)
    except httpx.TimeoutException as exc:
        raise LlmProviderTransportError("timeout", timeout_origin=_provider_timeout_origin(exc)) from None
    except httpx.RequestError:
        raise LlmProviderTransportError("transport") from None


async def _provider_post_async(
    client: httpx.AsyncClient,
    url: str,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
    timeout: float,
) -> Any:
    try:
        return await client.post(
            url,
            headers=headers,
            json=body,
            timeout=timeout,
        )
    except httpx.TimeoutException as exc:
        raise LlmProviderTransportError("timeout", timeout_origin=_provider_timeout_origin(exc)) from None
    except httpx.RequestError:
        raise LlmProviderTransportError("transport") from None


def _configured_httpx_client(config: LlmConfig) -> LlmClient:
    """Create the production client while keeping injected test doubles simple."""

    client = HttpxLlmClient()
    try:
        client.api_style = config.api_style
    except (AttributeError, TypeError):
        pass
    return client
