"""Probe the selected model with synthetic content. Tool support is verified separately."""

from __future__ import annotations

import json
import os
import time
from typing import Any, Mapping

from .adapters import _completion_token_parameter, _reasoning_compatibility_parameters
from .config import LlmConfig, provider_identifier
from .transport import LlmClient, _configured_httpx_client


_PROVIDER_PROBE_TOOL_NAME = "confirm_pi_tool_call"
_PROVIDER_PROBE_KIND = "pi_tool_call"


def _probe_usage(usage: Any) -> dict[str, int]:
    fields = ("prompt_tokens", "completion_tokens", "total_tokens")
    if not isinstance(usage, dict) or not set(fields).issubset(usage):
        raise ValueError("gateway response missing usage metadata")
    counts = {field: usage[field] for field in fields}
    if any(type(value) is not int or value < 0 for value in counts.values()):
        raise ValueError("gateway response reported invalid token usage")
    total = counts["total_tokens"]
    if total <= 0 or total != counts["prompt_tokens"] + counts["completion_tokens"]:
        raise ValueError("gateway response reported inconsistent token usage")
    return counts


def probe_text_gateway(config: LlmConfig) -> dict[str, Any]:
    """Check the general model with synthetic text using its configured wire protocol."""
    if config.is_mock:
        raise ValueError("mock LLM provider cannot pass production verification")
    started = time.monotonic_ns()
    data = _configured_httpx_client(config).post_json(
        f"{config.base_url}/v1/chat/completions",
        {"Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json"},
        {
            "model": config.model,
            "messages": [{"role": "user", "content": "请回复 OK。"}],
            **_reasoning_compatibility_parameters(config),
            **_completion_token_parameter(config, 64),
        },
        min(float(config.timeout_seconds), _provider_probe_timeout_seconds()),
    )
    choices = data.get("choices")
    first_choice = choices[0] if isinstance(choices, list) and choices else None
    message = first_choice.get("message") if isinstance(first_choice, Mapping) else None
    content = message.get("content") if isinstance(message, Mapping) else None
    if not isinstance(content, str) or not content.strip():
        raise ValueError("gateway returned no assistant text")
    # Some compatible services omit usage. A real assistant response still
    # demonstrates text capability. Only submit validated counts to billing.
    try:
        usage = _probe_usage(data.get("usage"))
    except ValueError:
        usage = None
    return {
        "operational": True,
        "probe_kind": "text",
        "model": config.model,
        "api_style": config.api_style,
        "probe_latency_ms": (time.monotonic_ns() - started + 999_999) // 1_000_000,
        "usage": usage,
    }


def _probe_tool_body(config: LlmConfig) -> dict[str, Any]:
    return {
        "model": config.model,
        "messages": [
            {
                "role": "user",
                "content": "调用 confirm_pi_tool_call，status 必须为 ok；不要输出正文。",
            }
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": _PROVIDER_PROBE_TOOL_NAME,
                    "description": "确认模型能够完成 Pi 实时教练所需的工具调用。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "status": {"type": "string", "enum": ["ok"]}
                        },
                        "required": ["status"],
                        "additionalProperties": False,
                    },
                },
            }
        ],
        "tool_choice": {
            "type": "function",
            "function": {"name": _PROVIDER_PROBE_TOOL_NAME},
        },
        "temperature": 0,
        "reasoning_effort": _provider_probe_reasoning_effort(config),
        **_reasoning_compatibility_parameters(config),
        **_completion_token_parameter(config, 64),
    }


def _validate_tool_result(data: dict[str, Any]) -> None:
    choices = data.get("choices") if isinstance(data, dict) else None
    message = (
        (choices[0].get("message") or {})
        if isinstance(choices, list) and choices
        else {}
    )
    tool_calls = message.get("tool_calls") if isinstance(message, Mapping) else None
    if not isinstance(tool_calls, list):
        raise ValueError("gateway did not return the required Pi tool call")
    matched_call = next(
        (
            call
            for call in tool_calls
            if isinstance(call, Mapping)
            and isinstance(call.get("function"), Mapping)
            and str(call["function"].get("name") or "").strip()
            == _PROVIDER_PROBE_TOOL_NAME
        ),
        None,
    )
    if matched_call is None:
        raise ValueError("gateway returned the wrong Pi tool call")
    raw_arguments = matched_call["function"].get("arguments")
    try:
        arguments = (
            json.loads(raw_arguments)
            if isinstance(raw_arguments, str)
            else dict(raw_arguments)
            if isinstance(raw_arguments, Mapping)
            else None
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        arguments = None
    if arguments != {"status": "ok"}:
        raise ValueError("gateway returned invalid Pi tool arguments")


def probe_gateway(
    config: LlmConfig,
    client: LlmClient | None = None,
) -> dict[str, Any]:
    """Make one bounded required-tool request to verify Pi operability.

    A connection test and the realtime readiness gate answer different
    questions. The test must be allowed to finish after the realtime window so
    the UI can distinguish "reachable but slow" from "unreachable". Readiness
    is calculated from the measured latency by the route layer. A plain text
    completion is deliberately insufficient: Pi requires the configured model
    and API style to complete a function call.
    """
    if config.is_mock:
        raise ValueError("mock LLM provider cannot pass production verification")
    client = client or _configured_httpx_client(config)
    started_at_ns = time.monotonic_ns()
    data = client.post_json(
        f"{config.base_url}/v1/chat/completions",
        {
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
        },
        _probe_tool_body(config),
        min(float(config.timeout_seconds), _provider_probe_timeout_seconds()),
    )
    _validate_tool_result(data)
    usage = _probe_usage(data.get("usage"))
    elapsed_ns = max(0, time.monotonic_ns() - started_at_ns)
    probe_latency_ms = (elapsed_ns + 999_999) // 1_000_000
    return {
        "operational": True,
        "probe_kind": _PROVIDER_PROBE_KIND,
        "tool_call_ready": True,
        "provider": provider_identifier(config),
        "model": config.model,
        "api_style": config.api_style,
        "probe_latency_ms": probe_latency_ms,
        "usage": usage,
    }


def _provider_probe_timeout_seconds() -> float:
    """Return the maximum wait for an explicit provider connection test.

    Keep this separate from the realtime readiness cutoff. A relay that takes
    four seconds should produce a visible "connected but slow" result rather
    than an opaque timeout, while a broken relay must still fail promptly.
    """

    raw = str(os.environ.get("LLM_GATEWAY_PROBE_TIMEOUT_SECONDS") or "").strip()
    try:
        value = float(raw)
    except ValueError:
        return 10.0
    return value if 1.0 <= value <= 30.0 else 10.0


def _provider_probe_reasoning_effort(config: LlmConfig) -> str:
    """Mirror Pi's lowest safe reasoning level for a terminal-only probe."""

    model = str(config.model or "").strip().lower()
    if model.startswith("gpt-5") and "codex-spark" not in model:
        return "none"
    return "low"
