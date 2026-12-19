"""Bounded durable reasons for post-meeting request failures."""
from __future__ import annotations

from fastapi import HTTPException
from .llm_service import LlmProviderHttpError, LlmProviderTransportError


class PostMeetingFailure(RuntimeError):
    def __init__(self, *, error_class: str, status_code: int | None, retryable: bool = False) -> None:
        self.durable_error_class = error_class
        self.status_code = status_code
        self.retryable = retryable
        # Never retain upstream detail, credentials, transcript or an arbitrary
        # HTTP error body in durable output or executor messages.
        super().__init__(error_class)


def permanent_post_meeting_failure(error: HTTPException) -> PostMeetingFailure | None:
    status = error.status_code
    if not 400 <= status < 500 or status in {408, 425, 429}:
        return None
    detail = error.detail if isinstance(error.detail, str) else ""
    if status == 404 and detail.startswith("ASR live session not found:"):
        code = "post_meeting_source_missing"
    elif status == 409 and detail.startswith("ASR live session ") and "is not eligible for enabled LLM execution; blockers:" in detail:
        code = "post_meeting_source_ineligible"
    elif status == 409 and detail == "mock LLM provider cannot create production derivations":
        code = "post_meeting_provider_ineligible"
    elif status in {401, 403}:
        code = "post_meeting_provider_auth_invalid"
    else:
        code = "post_meeting_request_invalid"
    return PostMeetingFailure(error_class=code, status_code=status)


def post_meeting_provider_failure(error: LlmProviderHttpError | LlmProviderTransportError) -> PostMeetingFailure:
    if isinstance(error, LlmProviderTransportError):
        code = "provider_timeout" if error.category == "timeout" else "provider_transport"
    elif error.status_code in {401, 403}:
        code = "post_meeting_provider_auth_invalid"
    elif error.status_code == 429:
        code = "provider_429"
    elif error.category == "timeout":
        code = "provider_timeout"
    elif error.retryable:
        code = "post_meeting_provider_unavailable"
    else:
        code = "post_meeting_request_invalid"
    return PostMeetingFailure(error_class=code, status_code=error.status_code, retryable=error.retryable)
