"""Explicit outbound Provider proxy; system proxy settings remain opt-in."""

from __future__ import annotations

import ipaddress
import os
import ssl
from typing import Any
from urllib.parse import urlsplit

import httpx

LOCAL_PROXY_FAILURE = "本地代理地址连接失败，请检查代理或移除 LLM_GATEWAY_PROXY_URL"
_DIRECT_MOUNTS = ("all://localhost", "all://127.0.0.1", "all://[::1]")
_DIRECT_HOSTS = frozenset(urlsplit(pattern).hostname for pattern in _DIRECT_MOUNTS)


def provider_httpx_options() -> dict[str, Any]:
    options: dict[str, Any] = {"trust_env": False}
    proxy = str(os.environ.get("LLM_GATEWAY_PROXY_URL") or "").strip()
    if not proxy:
        return options
    try:
        parsed = urlsplit(proxy)
        valid = (
            parsed.scheme in {"http", "https"}
            and bool(parsed.hostname)
            and parsed.port != 0
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
            and not any(ord(char) < 32 or char.isspace() for char in proxy)
        )
    except ValueError:
        valid = False
    if not valid:
        # Proxy URLs may contain credentials; never echo a rejected value.
        raise ValueError("LLM_GATEWAY_PROXY_URL must be a valid HTTP(S) proxy URL")
    options["proxy"] = proxy
    # An explicit HTTPX proxy does not consult NO_PROXY. Keep UI-selected
    # local Providers reachable without sending loopback requests to it.
    options["mounts"] = dict.fromkeys(_DIRECT_MOUNTS)
    return options


def _uses_local_proxy(base_url: str) -> bool:
    try:
        proxy = provider_httpx_options().get("proxy")
        if not proxy or urlsplit(base_url).hostname in _DIRECT_HOSTS:
            return False
        host = urlsplit(proxy).hostname
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def local_proxy_connect_failed(error: Exception, base_url: str) -> bool:
    """Check transport phases only. Never reflect exception text, headers or proxy credentials."""
    if getattr(error, "status_code", None) is not None or not _uses_local_proxy(base_url):
        return False
    # llm_service raises its redacted transport wrapper from None; the original
    # HTTPX exception remains in __context__. TLS may fail *after* a proxy tunnel opens.
    seen = set()
    current: BaseException | None = error
    connecting = getattr(error, "timeout_origin", None) == "connect"
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLError):
            return False
        if isinstance(current, (httpx.ConnectError, httpx.ConnectTimeout, ConnectionRefusedError)):
            connecting = True
        elif isinstance(current, httpx.RequestError):
            return False
        current = current.__cause__ or current.__context__
    return connecting
