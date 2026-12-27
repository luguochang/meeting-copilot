from __future__ import annotations

from typing import Any, Mapping


class StaleEvidenceError(RuntimeError):
    """A durable operation referenced a transcript revision that no longer exists."""

    retryable = False


class TranscriptRevisionIdentityConflict(RuntimeError):
    """One revision id was reused for a different target, version, or result."""

    retryable = False


class JobLeaseLostError(RuntimeError):
    """A streaming side effect arrived after its durable job lease was lost."""

    retryable = False


class MeetingDeletedError(RuntimeError):
    """A durable deletion fence rejected a late meeting write."""

    retryable = False


class RecordingRecoveryConflict(RuntimeError):
    """A capture resumed after recovery selected an expired lease snapshot."""

    retryable = True


class IntelligenceProjectionError(RuntimeError):
    """A structured intelligence result failed the durable evidence barrier."""

    retryable = False


class IntelligenceEvidenceSuperseded(IntelligenceProjectionError):
    """The transcript changed while an intelligence request was in flight."""

    superseded = True


class IntelligenceDeadlineExceeded(IntelligenceProjectionError):
    """An intelligence response arrived after its realtime usefulness window."""

    superseded = True


class ReviewDocumentConflict(RuntimeError):
    def __init__(self, *, expected_revision: int, current_document: Mapping[str, Any] | None) -> None:
        current_revision = int(current_document["revision"]) if current_document is not None else 0
        super().__init__(f"review document revision conflict: expected {expected_revision}, current {current_revision}")
        self.expected_revision = int(expected_revision)
        self.current_revision = current_revision
        self.current_document = dict(current_document) if current_document is not None else None


class ReviewSourceChangedError(RuntimeError):
    """Retry against fresh source instead of labeling late AI output current."""

    durable_error_class = "review_source_changed"


class SpeakerLabelConflict(ValueError):
    """A manual speaker label is already assigned within the same meeting."""


class SpeakerAttributionConflict(ValueError):
    """A speaker attribution identity was replayed with different content."""


class SpeakerAttributionRevisionConflict(ValueError):
    """A speaker attribution arrived after a newer segment projection exists."""
