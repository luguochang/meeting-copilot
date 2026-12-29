from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class ParagraphRevision:
    target_id: str
    expected_revision: int
    corrected_text: str
    change_count: int
    changed: bool


@dataclass(frozen=True)
class TopicUpdate:
    operation: str
    title: str
    summary: str
    evidence_segment_ids: tuple[str, ...]
    evidence_quote: str


@dataclass(frozen=True)
class StateChange:
    kind: str
    operation: str
    item_id: str
    content: str
    owner: str | None
    deadline: str | None
    status: str | None
    evidence_segment_ids: tuple[str, ...]
    evidence_quote: str
    confidence: float


@dataclass(frozen=True)
class FollowUp:
    question: str
    reason: str
    evidence_segment_ids: tuple[str, ...]
    evidence_quote: str
    urgency: str
    coach_event_type: str | None = None
    title: str | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class CoachIntervention:
    event_type: str
    title: str
    recommendation: str
    reason: str
    evidence_segment_ids: tuple[str, ...]
    evidence_quote: str
    urgency: str
    confidence: float
    origin: str | None = None
    local_reflex_kind: str | None = None
    runtime_used: str | None = None
    pi_provider_attempted: bool | None = None
    valid_until_ms: int | None = None
    coaching_package: Mapping[str, Any] | None = None
    source_evidence: tuple[Mapping[str, Any], ...] = ()
    analysis_kind: str | None = None
    proposal_type: str | None = None
    topic_id: str | None = None
    analysis_basis_revision: int | None = None
    supporting_facts: tuple[Mapping[str, Any], ...] = ()
    assumptions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Serialize one coach card for independent event persistence."""

        payload = {
            "event_type": self.event_type,
            "title": self.title,
            "recommendation": self.recommendation,
            # Keep the product-facing card vocabulary explicit while retaining
            # ``reason``/``recommendation`` for older API consumers.  The
            # application adds validity and lifecycle metadata at projection
            # time because those values depend on the durable job clock.
            "why_now": self.reason,
            "say_this": self.recommendation,
            "reason": self.reason,
            "evidence_segment_ids": list(self.evidence_segment_ids),
            "evidence_quote": self.evidence_quote,
            "urgency": self.urgency,
            "confidence": self.confidence,
        }
        if self.origin is not None:
            payload["origin"] = self.origin
        if self.local_reflex_kind is not None:
            payload["local_reflex_kind"] = self.local_reflex_kind
        if self.runtime_used is not None:
            payload["runtime_used"] = self.runtime_used
        if self.pi_provider_attempted is not None:
            payload["pi_provider_attempted"] = self.pi_provider_attempted
        if self.valid_until_ms is not None:
            payload["valid_until_ms"] = self.valid_until_ms
        if self.coaching_package is not None:
            payload["coaching_package"] = dict(self.coaching_package)
        if self.source_evidence:
            payload["source_evidence"] = [dict(item) for item in self.source_evidence]
        if self.analysis_kind is not None:
            payload.update(analysis_kind=self.analysis_kind, proposal_type=self.proposal_type,
                           topic_id=self.topic_id, analysis_basis_revision=self.analysis_basis_revision,
                           supporting_facts=[dict(item) for item in self.supporting_facts],
                           assumptions=list(self.assumptions))
        return payload

    def to_follow_up(self) -> FollowUp:
        return FollowUp(
            question=self.recommendation,
            reason=self.reason,
            evidence_segment_ids=self.evidence_segment_ids,
            evidence_quote=self.evidence_quote,
            urgency=self.urgency,
            coach_event_type=self.event_type,
            title=self.title,
            confidence=self.confidence,
        )


@dataclass(frozen=True)
class RealtimeIntelligenceResponse:
    paragraph_revisions: tuple[ParagraphRevision, ...]
    topic_update: TopicUpdate | None
    state_changes: tuple[StateChange, ...]
    follow_up: FollowUp | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "paragraph_revisions": [asdict(item) for item in self.paragraph_revisions],
            "topic_update": asdict(self.topic_update) if self.topic_update is not None else None,
            "state_changes": [
                {
                    **asdict(item),
                    "type": item.kind,
                    "evidence_segment_ids": list(item.evidence_segment_ids),
                }
                for item in self.state_changes
            ],
            "follow_up": (
                {
                    **asdict(self.follow_up),
                    "evidence_segment_ids": list(self.follow_up.evidence_segment_ids),
                }
                if self.follow_up is not None
                else None
            ),
        }
