from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from meeting_copilot_web_mvp.coach_skills import normalize_coach_skill_id
from meeting_copilot_web_mvp.participation_contract import PARTICIPATION_PROFILE, normalize_participation_metadata

from .paragraphs import IntelligenceParagraph, IntelligenceSemanticWindow
from .rules import (
    _ROLLING_STATE_KEYS,
    _TRIGGER_TYPES,
    MAX_CONTEXT_PARAGRAPHS,
    MAX_GLOSSARY_ITEM_CHARACTERS,
    MAX_GLOSSARY_ITEMS,
    MAX_NEW_PARAGRAPHS,
    MAX_RETRIEVAL_PARAGRAPHS,
    MAX_ROLLING_STATE_BYTES,
    MAX_SEMANTIC_WINDOWS,
)
from .validation import _json_compatible, _optional_text, _positive_integer, _required_text


def _request_identity(
    meeting_id, coach_profile, request_metadata, document_evidence, state_revision, trigger_type,
    user_request, work_item_id, new_paragraphs,
):
    normalized_meeting_id = _required_text(meeting_id, "meeting_id", maximum=240)
    bounded_metadata = normalize_participation_metadata(coach_profile, request_metadata)
    source_limit, source_character_limit = (12, 8_000) if coach_profile == PARTICIPATION_PROFILE else (6, 3_600)
    if len(document_evidence) > source_limit or any(item.get("source_type") not in {"document", "meeting_attachment"} for item in document_evidence) or sum(len(str(item.get("quote") or "")) for item in document_evidence) > source_character_limit:
        raise ValueError("document evidence must be a bounded typed source list")
    normalized_revision = _positive_integer(state_revision, "state_revision")
    normalized_trigger_type = _required_text(
        trigger_type, "trigger_type", maximum=40
    ).casefold()
    if normalized_trigger_type not in _TRIGGER_TYPES:
        raise ValueError(
            "trigger_type must be delta, transcript_delta, task_due, user_request, answer_ready, or discussion_update"
        )
    normalized_work_item_id = _optional_text(work_item_id, maximum=240)
    normalized_user_request = _optional_text(user_request, maximum=2_000)
    if not isinstance(new_paragraphs, Sequence) or isinstance(new_paragraphs, (str, bytes)):
        raise ValueError("new_paragraphs must be an array")
    if len(new_paragraphs) > MAX_NEW_PARAGRAPHS:
        raise ValueError(f"new_paragraphs must contain at most {MAX_NEW_PARAGRAPHS} items")
    if normalized_trigger_type in {"delta", "transcript_delta"} and not new_paragraphs:
        raise ValueError(f"delta new_paragraphs must contain 1 to {MAX_NEW_PARAGRAPHS} items")
    if normalized_trigger_type == "task_due" and normalized_work_item_id is None:
        raise ValueError("task_due requires work_item_id")
    if normalized_trigger_type == "answer_ready" and normalized_work_item_id is None:
        raise ValueError("answer_ready requires work_item_id")
    if normalized_trigger_type == "user_request" and normalized_user_request is None:
        raise ValueError("user_request trigger requires user_request")
    return normalized_meeting_id, bounded_metadata, normalized_revision, normalized_trigger_type, normalized_work_item_id, normalized_user_request


def _request_paragraphs(
    context_paragraphs, retrieval_paragraphs, rolling_state, allow_paragraph_revisions,
    new_paragraphs, semantic_windows, normalized_trigger_type,
):
    if not isinstance(context_paragraphs, Sequence) or isinstance(context_paragraphs, (str, bytes)):
        raise ValueError("context_paragraphs must be an array")
    if len(context_paragraphs) > MAX_CONTEXT_PARAGRAPHS:
        raise ValueError(f"context_paragraphs must contain at most {MAX_CONTEXT_PARAGRAPHS} items")
    raw_retrieval_paragraphs = list(retrieval_paragraphs or [])
    if len(raw_retrieval_paragraphs) > MAX_RETRIEVAL_PARAGRAPHS:
        raise ValueError(f"retrieval_paragraphs must contain at most {MAX_RETRIEVAL_PARAGRAPHS} items")
    if not isinstance(rolling_state, Mapping):
        raise ValueError("rolling_state must be an object")
    if not isinstance(allow_paragraph_revisions, bool):
        raise ValueError("allow_paragraph_revisions must be a boolean")

    new_items = tuple(
        IntelligenceParagraph.from_payload(item, field=f"new_paragraphs[{index}]")
        for index, item in enumerate(new_paragraphs)
    )
    context_items = tuple(
        IntelligenceParagraph.from_payload(item, field=f"context_paragraphs[{index}]")
        for index, item in enumerate(context_paragraphs)
    )
    retrieval_items = tuple(
        IntelligenceParagraph.from_payload(item, field=f"retrieval_paragraphs[{index}]")
        for index, item in enumerate(raw_retrieval_paragraphs)
    )
    all_ids = [item.id for item in (*retrieval_items, *context_items, *new_items)]
    if len(set(all_ids)) != len(all_ids):
        raise ValueError("paragraph ids must be unique within one intelligence request")
    raw_windows = list(semantic_windows or [])
    if len(raw_windows) > MAX_SEMANTIC_WINDOWS:
        raise ValueError(f"semantic_windows must contain at most {MAX_SEMANTIC_WINDOWS} items")
    allowed_segment_ids = frozenset(all_ids)
    window_items = tuple(
        IntelligenceSemanticWindow.from_payload(
            item,
            field=f"semantic_windows[{index}]",
            allowed_segment_ids=allowed_segment_ids,
        )
        for index, item in enumerate(raw_windows)
    )
    if len({item.id for item in window_items}) != len(window_items):
        raise ValueError("semantic window ids must be unique within one intelligence request")
    if (
        normalized_trigger_type == "task_due"
        and not new_items
        and not context_items
        and not retrieval_items
    ):
        raise ValueError("task_due without new_paragraphs requires persisted evidence context")
    return new_items, context_items, retrieval_items, window_items


def _meeting_options(
    meeting_goal, coach_skill_id, allow_paragraph_revisions, participant_role, bounded_focus,
    document_evidence, knowledge_context, input_context, user_memory, coach_profile,
    bounded_metadata,
):
    return dict(
        meeting_goal=_optional_text(meeting_goal, maximum=2_000),
        coach_skill_id=normalize_coach_skill_id(coach_skill_id),
        allow_paragraph_revisions=allow_paragraph_revisions,
        participant_role=_optional_text(participant_role, maximum=200),
        focus_points=tuple(bounded_focus),
        document_evidence=tuple(dict(item) for item in document_evidence),
        knowledge_context=dict(knowledge_context or {}),
        input_context=dict(input_context or {}),
        user_memory=dict(user_memory or {}),
        coach_profile=str(coach_profile or "legacy"),
        request_metadata=bounded_metadata,
    )


def _request_state(rolling_state):
    bounded_state = {
        key: _json_compatible(value) for key, value in rolling_state.items() if key in _ROLLING_STATE_KEYS
    }
    encoded_state = json.dumps(
        bounded_state,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if len(encoded_state) > MAX_ROLLING_STATE_BYTES:
        raise ValueError("rolling_state exceeds its bounded size")
    return bounded_state


def _request_glossary_and_focus(glossary, focus_points):
    glossary_items: list[str] = []
    for raw_item in list(glossary or [])[:MAX_GLOSSARY_ITEMS]:
        item = _optional_text(raw_item, maximum=MAX_GLOSSARY_ITEM_CHARACTERS)
        if item and item not in glossary_items:
            glossary_items.append(item)

    if not isinstance(focus_points, Sequence) or isinstance(focus_points, (str, bytes)):
        raise ValueError("focus_points must be an array")
    if len(focus_points) > 12:
        raise ValueError("focus_points must contain at most 12 items")
    bounded_focus: list[str] = []
    for raw_item in focus_points:
        item = _optional_text(raw_item, maximum=200)
        if item and item not in bounded_focus:
            bounded_focus.append(item)
    return glossary_items, bounded_focus



@dataclass(frozen=True)
class RealtimeIntelligenceRequest:
    meeting_id: str
    state_revision: int
    trigger_type: str
    work_item_id: str | None
    user_request: str | None
    new_paragraphs: tuple[IntelligenceParagraph, ...]
    context_paragraphs: tuple[IntelligenceParagraph, ...]
    retrieval_paragraphs: tuple[IntelligenceParagraph, ...]
    semantic_windows: tuple[IntelligenceSemanticWindow, ...]
    rolling_state: Mapping[str, Any]
    glossary: tuple[str, ...]
    meeting_goal: str | None
    coach_skill_id: str
    allow_paragraph_revisions: bool
    participant_role: str | None = None
    focus_points: tuple[str, ...] = ()
    document_evidence: tuple[Mapping[str, Any], ...] = ()
    knowledge_context: Mapping[str, Any] = field(default_factory=dict)
    input_context: Mapping[str, Any] = field(default_factory=dict)
    user_memory: Mapping[str, Any] = field(default_factory=dict)
    coach_profile: str = "legacy"
    request_metadata: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def from_payload(
        cls,
        *,
        meeting_id: Any,
        state_revision: Any,
        trigger_type: Any = "delta",
        work_item_id: Any = None,
        user_request: Any = None,
        new_paragraphs: Sequence[Mapping[str, Any]],
        context_paragraphs: Sequence[Mapping[str, Any]],
        retrieval_paragraphs: Sequence[Mapping[str, Any]] | None = None,
        semantic_windows: Sequence[Mapping[str, Any]] | None = None,
        rolling_state: Mapping[str, Any],
        glossary: Sequence[Any] | None = None,
        meeting_goal: Any = None,
        coach_skill_id: Any = "general",
        allow_paragraph_revisions: bool = True,
        participant_role: Any = None,
        focus_points: Sequence[Any] = (),
        document_evidence: Sequence[Mapping[str, Any]] = (),
        knowledge_context: Mapping[str, Any] | None = None,
        input_context: Mapping[str, Any] | None = None,
        user_memory: Mapping[str, Any] | None = None,
        coach_profile: Any = "legacy",
        request_metadata: Mapping[str, Any] | None = None,
    ) -> "RealtimeIntelligenceRequest":
        normalized_meeting_id, bounded_metadata, normalized_revision, normalized_trigger_type, normalized_work_item_id, normalized_user_request = _request_identity(
            meeting_id, coach_profile, request_metadata, document_evidence, state_revision, trigger_type,
            user_request, work_item_id, new_paragraphs,
        )
        new_items, context_items, retrieval_items, window_items = _request_paragraphs(
            context_paragraphs, retrieval_paragraphs, rolling_state, allow_paragraph_revisions,
            new_paragraphs, semantic_windows, normalized_trigger_type,
        )


        bounded_state = _request_state(rolling_state)

        glossary_items, bounded_focus = _request_glossary_and_focus(glossary, focus_points)


        return cls(
            meeting_id=normalized_meeting_id,
            state_revision=normalized_revision,
            trigger_type=normalized_trigger_type,
            work_item_id=normalized_work_item_id,
            user_request=normalized_user_request,
            new_paragraphs=new_items,
            context_paragraphs=context_items,
            retrieval_paragraphs=retrieval_items,
            semantic_windows=window_items,
            rolling_state=bounded_state,
            glossary=tuple(glossary_items),
            **_meeting_options(
                meeting_goal, coach_skill_id, allow_paragraph_revisions, participant_role, bounded_focus,
                document_evidence, knowledge_context, input_context, user_memory, coach_profile,
                bounded_metadata,
            ),
        )

    @property
    def paragraphs_by_id(self) -> dict[str, IntelligenceParagraph]:
        return {item.id: item for item in (*self.retrieval_paragraphs, *self.context_paragraphs, *self.new_paragraphs)}

    @property
    def writable_paragraph_ids(self) -> frozenset[str]:
        return frozenset(item.id for item in self.new_paragraphs)

    @property
    def input_characters(self) -> int:
        return sum(len(item.text) for item in (*self.context_paragraphs, *self.new_paragraphs)) + sum(
            len(item.text) for item in self.semantic_windows
        )
