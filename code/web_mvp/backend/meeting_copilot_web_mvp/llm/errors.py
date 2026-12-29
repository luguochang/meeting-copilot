"""Classify provider failures without reflecting arbitrary upstream error text."""

from __future__ import annotations

from typing import Any

import httpx

from .adapters import _validated_api_style


_SAFE_PROVIDER_ERROR_CODES = frozenset(
    {
        "API_KEY_REQUIRED",
        "AUTHENTICATION_ERROR",
        "ENDPOINT_NOT_FOUND",
        "INSUFFICIENT_QUOTA",
        "INVALID_API_KEY",
        "INVALID_MODEL",
        "INVALID_REQUEST_ERROR",
        "MODEL_NOT_FOUND",
        "NO_AVAILABLE_ACCOUNTS",
        "PERMISSION_DENIED",
        "RATE_LIMIT_EXCEEDED",
        "UNSUPPORTED_ENDPOINT",
        "UNSUPPORTED_PARAMETER",
    }
)


class LlmProviderHttpError(RuntimeError):
    """A redacted provider HTTP failure safe for logs and API responses."""

    def __init__(
        self,
        status_code: int,
        *,
        provider_code: str | None = None,
        api_style: str | None = None,
    ) -> None:
        self.status_code = int(status_code)
        self.provider_code = _safe_provider_error_code(provider_code)
        self.api_style = (
            _validated_api_style(api_style)
            if api_style is not None
            else None
        )
        self.category = _provider_error_category(self.status_code)
        self.retryable = self.status_code in {408, 409, 425, 429, 504} or self.status_code >= 500
        suffix = f":{self.provider_code}" if self.provider_code else ""
        super().__init__(f"llm_provider_http_{self.category}:{self.status_code}{suffix}")


class LlmProviderTransportError(RuntimeError):
    def __init__(self, category: str, *, timeout_origin: str = "unknown") -> None:
        self.category = category if category in {"timeout", "transport"} else "transport"
        self.retryable = True
        self.status_code = None
        self.provider_code = None
        self.timeout_origin = (
            timeout_origin
            if self.category == "timeout" and timeout_origin in {"pool", "connect", "read", "write"}
            else "unknown"
        )
        super().__init__(f"llm_provider_{self.category}")


def provider_failure_message(error: Exception) -> str:
    """Return an actionable message without reflecting provider response text."""

    if isinstance(error, LlmProviderHttpError):
        code = f"，错误码 {error.provider_code}" if error.provider_code else ""
        if error.category == "authentication":
            if error.api_style == "responses":
                return (
                    f"AI 中转站认证失败（HTTP {error.status_code}{code}）。"
                    "请确认 API Key 与当前应用保存的一致；该中转站的 Responses 认证路由也可能不兼容，"
                    "可切换到 Chat Completions 后重试"
                )
            return (
                f"AI 中转站认证失败（HTTP {error.status_code}{code}）。"
                "请确认 API Key 与当前应用保存的一致，并检查 Chat Completions 和模型访问权限"
            )
        if error.category == "rate_limit":
            return f"AI 中转站限流或额度不足（HTTP {error.status_code}{code}），请稍后重试"
        if error.category == "provider_client":
            return f"AI 中转站不支持当前模型或请求协议（HTTP {error.status_code}{code}）"
        if error.category == "provider_server":
            return f"AI 中转站服务暂时不可用（HTTP {error.status_code}{code}）"
        if error.category == "timeout":
            return f"AI 中转站请求超时（HTTP {error.status_code}{code}）"
    if isinstance(error, LlmProviderTransportError):
        if error.category == "timeout":
            return "AI 中转站请求超时，请稍后重试"
        return "无法连接 AI 中转站，请检查网络和中转站地址"
    if isinstance(error, httpx.TimeoutException):
        return "AI 中转站请求超时，请稍后重试"
    if isinstance(error, httpx.RequestError):
        return "无法连接 AI 中转站，请检查网络和中转站地址"
    return f"LLM 探测失败: {type(error).__name__}"


def _provider_timeout_origin(error: httpx.TimeoutException) -> str:
    """Keep only the known timeout phase, never exception text or request data."""

    for timeout_type, origin in (
        (httpx.PoolTimeout, "pool"),
        (httpx.ConnectTimeout, "connect"),
        (httpx.ReadTimeout, "read"),
        (httpx.WriteTimeout, "write"),
    ):
        if isinstance(error, timeout_type):
            return origin
    return "unknown"


def _response_status(response: Any) -> int:
    value = getattr(response, "status_code", 200)
    return int(value) if type(value) is int else 200


def _response_payload(response: Any) -> Any:
    try:
        return response.json()
    except (TypeError, ValueError):
        return None


def _require_success_payload(
    response: Any,
    payload: Any,
    *,
    api_style: str | None = None,
) -> dict[str, Any]:
    status_code = _response_status(response)
    if status_code >= 400:
        raise LlmProviderHttpError(
            status_code,
            provider_code=_provider_error_code(payload),
            api_style=api_style,
        )
    if not isinstance(payload, dict):
        raise ValueError("LLM provider returned invalid JSON")
    return payload


def _provider_error_category(status_code: int) -> str:
    if status_code in {401, 403}:
        return "authentication"
    if status_code == 429:
        return "rate_limit"
    if status_code in {408, 504}:
        return "timeout"
    if status_code >= 500:
        return "provider_server"
    return "provider_client"


def _provider_error_code(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    nested = payload.get("error")
    if isinstance(nested, dict):
        return _safe_provider_error_code(nested.get("code") or nested.get("type"))
    return _safe_provider_error_code(payload.get("code") or payload.get("type"))


def _safe_provider_error_code(value: Any) -> str | None:
    normalized = str(value or "").strip().upper()
    return normalized if normalized in _SAFE_PROVIDER_ERROR_CODES else None
