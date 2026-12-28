"""Interfaces and failure signals shared by streaming recognizers."""
from __future__ import annotations

from typing import Any, NotRequired, Protocol, TypedDict

from ..funasr_resident import FunasrResidentUnavailableError


class _FunasrBoundaryRecoveryFailed(FunasrResidentUnavailableError):
    def __init__(self, error_code: str):
        super().__init__(error_code)
        self.error_code = error_code


class StreamRecognizer(Protocol):
    def recognize_chunk(self, pcm: bytes) -> list[dict[str, Any]]: ...
    def finalize(self) -> list[dict[str, Any]]: ...

    def abort(self) -> None: ...


class AsrSidecarUnavailableError(RuntimeError):
    pass


class ASRProviderMetadata(TypedDict):
    """Provider metadata used before a live session is projected to storage."""

    provider: str
    provider_mode: str
    is_mock: bool
    fallback_used: bool
    degradation_reasons: list[str]
    asr_runtime_profile: NotRequired[dict[str, Any]]


class FakeStreamRecognizer:
    """Deterministic recognizer for tests / no-sherpa fallback."""

    provider = "fake"
    provider_mode = "mock"
    is_mock = True
    fallback_used = True
    degradation_reasons = ["real_asr_sidecar_unavailable"]

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._seq = 0

    def recognize_chunk(self, pcm: bytes) -> list[dict[str, Any]]:
        self._seq += 1
        return [
            {
                "event_type": "partial",
                "segment_id": f"stream_seg_{self.session_id}",
                "text": f"partial {self._seq} ({len(pcm)} bytes)",
                "start_ms": (self._seq - 1) * 300,
                "end_ms": self._seq * 300,
                "confidence": 0.7,
            }
        ]

    def finalize(self) -> list[dict[str, Any]]:
        return [
            {
                "event_type": "final",
                "segment_id": f"stream_seg_{self.session_id}",
                "text": f"final transcript for {self.session_id}",
                "start_ms": 0,
                "end_ms": self._seq * 300,
                "confidence": 0.9,
            }
        ]

    def abort(self) -> None:
        return None
