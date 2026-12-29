"""Validate model names and credential destinations before sending any request."""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx


_AUDIT_VALUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")


def _safe_audit_value(value: Any, *, fallback: str) -> str:
    normalized = str(value or "").strip()
    lowered = normalized.lower()
    if (
        not _AUDIT_VALUE_RE.fullmatch(normalized)
        or "://" in normalized
        or "api_key" in lowered
        or "authorization" in lowered
        or re.search(r"(?:^|[^a-z0-9])sk-[a-z0-9_-]+", lowered)
    ):
        return fallback
    return normalized


def _validated_base_url(value: str) -> str:
    raw = str(value or "").strip()
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("LLM gateway base_url must be an absolute http(s) URL")
    if parsed.scheme == "http":
        try:
            is_loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback:
            raise ValueError("remote LLM gateway base_url must use HTTPS")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("LLM gateway base_url must not contain userinfo")
    if parsed.query:
        raise ValueError("LLM gateway base_url must not contain query parameters")
    if parsed.fragment:
        raise ValueError("LLM gateway base_url must not contain a fragment")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("LLM gateway base_url contains an invalid port") from exc
    normalized_path = parsed.path.rstrip("/")
    if normalized_path == "/v1":
        normalized_path = ""
    return urlunsplit((parsed.scheme, parsed.netloc, normalized_path, "", ""))


def same_provider_origin(saved_base_url: str, requested_base_url: str) -> bool:
    """Compare credential destinations using the provider transport's URL parser."""
    try:
        saved = httpx.URL(_validated_base_url(saved_base_url))
        requested = httpx.URL(_validated_base_url(requested_base_url))
    except (ValueError, httpx.InvalidURL):
        return False
    return (saved.scheme, saved.raw_host, saved.port) == (requested.scheme, requested.raw_host, requested.port)


def _validated_model_name(value: str) -> str:
    normalized = str(value or "").strip()
    if not normalized or len(normalized) > 128 or any(ord(char) < 32 or ord(char) == 127 for char in normalized):
        raise ValueError("LLM model must contain 1 to 128 printable characters")
    return normalized


def _gateway_host(base_url: str) -> str:
    parsed = urlsplit(base_url)
    host = str(parsed.hostname or "invalid_gateway")
    try:
        port = parsed.port
    except ValueError:
        port = None
    return f"{host}:{port}" if port is not None else host


def gateway_base_url_kind(base_url: str | None) -> str:
    """Classify a configured gateway without exposing its URL or credentials."""
    parsed = urlsplit(str(base_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return "not_configured"
    if parsed.hostname.lower() in {"127.0.0.1", "localhost", "::1"}:
        return "local"
    return "remote"
