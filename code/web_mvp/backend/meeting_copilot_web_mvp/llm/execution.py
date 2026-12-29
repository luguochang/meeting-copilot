"""Retry policy and response parsing shared by one-shot JSON tasks."""

from __future__ import annotations

import time

from .config import _log


def _strip_json_fences(content: str) -> str:
    text = content.strip()
    if text.startswith("```json"):
        text = text.removeprefix("```json").strip()
    if text.startswith("```"):
        text = text.removeprefix("```").strip()
    if text.endswith("```"):
        text = text.removesuffix("```").strip()
    return text


def _call_with_retry(client, url, headers, body, timeout, retries=2):
    """Retry only failures that can plausibly recover without user action."""
    last_exc = None
    for attempt in range(retries + 1):
        try:
            return client.post_json(url, headers, body, timeout)
        except Exception as exc:
            last_exc = exc
            retryable = bool(getattr(exc, "retryable", False))
            if attempt < retries and retryable:
                _log.warning("llm.call.retry", attempt=attempt + 1, error_code=type(exc).__name__)
                time.sleep(0.5 * (2 ** attempt))
            else:
                raise
    raise last_exc  # unreachable


def _usage_record(usage):
    return {name: int(usage.get(name, 0)) for name in ("prompt_tokens", "completion_tokens", "total_tokens")}
