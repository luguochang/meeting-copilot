"""Safe, bounded metadata for diagnostics and API failures."""

from __future__ import annotations


from .config import LlmConfig, provider_identifier
from .validation import _safe_audit_value


def provider_audit_metadata(
    config: LlmConfig,
    *,
    purpose: str,
    provider_lane: str | None = None,
    model_source: str | None = None,
) -> dict[str, str]:
    metadata = {
        "provider": _safe_audit_value(provider_identifier(config), fallback="redacted_provider"),
        "model": _safe_audit_value(config.model, fallback="redacted_model"),
        "purpose": _safe_audit_value(purpose, fallback="llm_request"),
    }
    if provider_lane is not None:
        metadata["provider_lane"] = _safe_audit_value(
            provider_lane,
            fallback="unclassified",
        )
    if model_source is not None:
        metadata["model_source"] = _safe_audit_value(
            model_source,
            fallback="unknown_model_source",
        )
    return metadata


def provider_error_payload(*, error_code: str, message: str) -> dict[str, str]:
    return {
        "error_code": _safe_audit_value(error_code, fallback="llm_provider_failed"),
        "message": str(message or "LLM provider request failed")[:160],
    }
