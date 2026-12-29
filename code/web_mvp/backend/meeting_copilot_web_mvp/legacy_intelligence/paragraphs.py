from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .rules import (
    _ASR_CORRECTION_STATUSES,
    _COACH_ORPHAN_LATIN_RE,
    _COACH_PROVISIONAL_ASR_STATUSES,
    _ROLE_HINTS,
    _SEMANTIC_WINDOW_STATUSES,
    _SOURCE_TRACKS,
    MAX_CONTEXT_PARAGRAPHS,
    MAX_NEW_PARAGRAPHS,
    MAX_PARAGRAPH_CHARACTERS,
    MAX_SEMANTIC_WINDOW_CHARACTERS,
)
from .validation import (
    _bounded_unique_text_items,
    _optional_confidence,
    _optional_non_negative_integer,
    _optional_text,
    _positive_integer,
    _required_text,
    _role_hint_for_source_track,
)


@dataclass(frozen=True)
class CoachCandidateEvent:
    """One deterministic, evidence-bound reason to ask the coach for a decision."""

    event_type: str
    evidence_segment_ids: tuple[str, ...]
    reason: str
    candidate_key: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "evidence_segment_ids": list(self.evidence_segment_ids),
            "reason": self.reason,
            "candidate_key": self.candidate_key,
        }


@dataclass(frozen=True)
class IntelligenceParagraph:
    id: str
    text: str
    revision: int
    start_ms: int | None
    end_ms: int | None
    speaker: str | None
    speaker_confidence: float | None
    source_track: str
    role_hint: str
    correction_status: str

    @classmethod
    def from_payload(cls, value: Mapping[str, Any], *, field: str) -> "IntelligenceParagraph":
        if not isinstance(value, Mapping):
            raise ValueError(f"{field} must be an object")
        paragraph_id = _required_text(value.get("id"), f"{field}.id", maximum=200)
        text = _required_text(
            value.get("text"),
            f"{field}.text",
            maximum=MAX_PARAGRAPH_CHARACTERS,
        )
        revision = _positive_integer(value.get("revision", 1), f"{field}.revision")
        start_ms = _optional_non_negative_integer(value.get("start_ms"), f"{field}.start_ms")
        end_ms = _optional_non_negative_integer(value.get("end_ms"), f"{field}.end_ms")
        if start_ms is not None and end_ms is not None and end_ms < start_ms:
            raise ValueError(f"{field}.end_ms must not precede start_ms")
        speaker = _optional_text(value.get("speaker"), maximum=120)
        speaker_confidence = _optional_confidence(
            value.get("speaker_confidence"),
            f"{field}.speaker_confidence",
        )
        source_track = _optional_text(value.get("source_track"), maximum=40) or "unknown"
        if source_track not in _SOURCE_TRACKS:
            raise ValueError(f"{field}.source_track is unsupported")
        role_hint = _optional_text(value.get("role_hint"), maximum=40) or _role_hint_for_source_track(source_track)
        if role_hint not in _ROLE_HINTS:
            raise ValueError(f"{field}.role_hint is unsupported")
        correction_status = _optional_text(value.get("correction_status"), maximum=40) or "unknown"
        if correction_status not in _ASR_CORRECTION_STATUSES:
            raise ValueError(f"{field}.correction_status is unsupported")
        return cls(
            id=paragraph_id,
            text=text,
            revision=revision,
            start_ms=start_ms,
            end_ms=end_ms,
            speaker=speaker,
            speaker_confidence=speaker_confidence,
            source_track=source_track,
            role_hint=role_hint,
            correction_status=correction_status,
        )

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "revision": self.revision,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "speaker": self.speaker,
            "speaker_confidence": self.speaker_confidence,
            "source_track": self.source_track,
            "role_hint": self.role_hint,
            "correction_status": self.correction_status,
            "evidence_quality": _coach_evidence_quality(self),
        }


def _window_sources(value):
    source_tracks = _bounded_unique_text_items(
        value.get("source_tracks"),
        f"{field}.source_tracks",
        maximum_items=3,
        maximum_characters=40,
    )
    if any(item not in _SOURCE_TRACKS for item in source_tracks):
        raise ValueError(f"{field}.source_tracks contains an unsupported value")
    role_hints = _bounded_unique_text_items(
        value.get("role_hints"),
        f"{field}.role_hints",
        maximum_items=3,
        maximum_characters=40,
    )
    if any(item not in _ROLE_HINTS for item in role_hints):
        raise ValueError(f"{field}.role_hints contains an unsupported value")
    return source_tracks, role_hints



@dataclass(frozen=True)
class IntelligenceSemanticWindow:
    id: str
    text: str
    revision: int
    start_ms: int | None
    end_ms: int | None
    status: str
    segment_ids: tuple[str, ...]
    source_tracks: tuple[str, ...]
    role_hints: tuple[str, ...]

    @classmethod
    def from_payload(
        cls,
        value: Mapping[str, Any],
        *,
        field: str,
        allowed_segment_ids: frozenset[str],
    ) -> "IntelligenceSemanticWindow":
        if not isinstance(value, Mapping):
            raise ValueError(f"{field} must be an object")
        window_id = _required_text(value.get("id"), f"{field}.id", maximum=240)
        text = _required_text(
            value.get("text"),
            f"{field}.text",
            maximum=MAX_SEMANTIC_WINDOW_CHARACTERS,
        )
        revision = _positive_integer(value.get("revision", 1), f"{field}.revision")
        start_ms = _optional_non_negative_integer(value.get("start_ms"), f"{field}.start_ms")
        end_ms = _optional_non_negative_integer(value.get("end_ms"), f"{field}.end_ms")
        if start_ms is not None and end_ms is not None and end_ms < start_ms:
            raise ValueError(f"{field}.end_ms must not precede start_ms")
        status = _optional_text(value.get("status"), maximum=20) or "active"
        if status not in _SEMANTIC_WINDOW_STATUSES:
            raise ValueError(f"{field}.status is unsupported")
        segment_ids = _bounded_unique_text_items(
            value.get("segment_ids"),
            f"{field}.segment_ids",
            maximum_items=MAX_NEW_PARAGRAPHS + MAX_CONTEXT_PARAGRAPHS,
            maximum_characters=200,
        )
        if not segment_ids:
            raise ValueError(f"{field}.segment_ids must not be empty")
        unknown_ids = set(segment_ids) - allowed_segment_ids
        if unknown_ids:
            raise ValueError(f"{field}.segment_ids reference paragraphs outside this request")
        source_tracks, role_hints = _window_sources(value)
        return cls(
            id=window_id,
            text=text,
            revision=revision,
            start_ms=start_ms,
            end_ms=end_ms,
            status=status,
            segment_ids=segment_ids,
            source_tracks=source_tracks,
            role_hints=role_hints,
        )

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "revision": self.revision,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "status": self.status,
            "segment_ids": list(self.segment_ids),
            "source_tracks": list(self.source_tracks),
            "role_hints": list(self.role_hints),
        }


def _coach_evidence_quality(paragraph: IntelligenceParagraph) -> str:
    if (
        paragraph.correction_status in _COACH_PROVISIONAL_ASR_STATUSES
        or _COACH_ORPHAN_LATIN_RE.search(paragraph.text)
    ):
        return "provisional"
    if paragraph.correction_status in {"changed", "no_change"}:
        return "reviewed"
    return "unknown"
