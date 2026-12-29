from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from meeting_copilot_web_mvp.coach_contract import COACH_ROLE_CONTRACT, COACH_ROLE_CONTRACT_VERSION

from .parsing import (
    _parse_follow_up,
    _parse_paragraph_revision,
    _parse_state_change,
    _parse_topic_update,
)
from .request import RealtimeIntelligenceRequest
from .responses import RealtimeIntelligenceResponse
from .validation import (
    IntelligenceResponseValidationError,
    _decode_json_object,
    _required_array,
    _required_text,
)


def _intelligence_output_contract():
    return {
        "empty_result": {
            "paragraph_revisions": [],
            "topic_update": None,
            "state_changes": [],
            "follow_up": None,
        },
        "paragraph_revisions": [
            {
                "target_id": "string: new_paragraphs.id",
                "expected_revision": "positive_integer: target.revision",
                "corrected_text": "non_empty_string",
                "change_count": "non_negative_integer; 0 iff text unchanged",
            }
        ],
        "topic_update": {
            "operation": "add|update",
            "title": "non_empty_string",
            "summary": "non_empty_string",
            "evidence_segment_ids": "non_empty_array: input paragraph ids",
            "evidence_quote": "non_empty verbatim substring of referenced paragraphs",
        },
        "state_changes": [
            {
                "type": "decision|action_item|risk|open_question",
                "operation": "add|update|resolve",
                "item_id": "non_empty_string",
                "content": "non_empty_string",
                "owner": "string|null",
                "deadline": "string|null",
                "status": "string|null",
                "evidence_segment_ids": "non_empty_array: input paragraph ids",
                "evidence_quote": "non_empty verbatim substring of referenced paragraphs",
                "confidence": "number: 0..1",
            }
        ],
        "follow_up": {
            "question": "non_empty_string",
            "reason": "non_empty_string",
            "evidence_segment_ids": "non_empty_array: input paragraph ids",
            "evidence_quote": "non_empty verbatim substring of referenced paragraphs",
            "urgency": "low|medium|high",
        },
    }

def build_realtime_intelligence_messages(
    request: RealtimeIntelligenceRequest,
) -> list[dict[str, str]]:
    """Build the only production prompt for incremental meeting semantics."""

    if not isinstance(request, RealtimeIntelligenceRequest):
        raise TypeError("request must be a RealtimeIntelligenceRequest")
    revision_rule = (
        "paragraph_revisions 只能修改 new_paragraphs 中的目标，context_paragraphs 只读；修正不得改变事实。"
        if request.allow_paragraph_revisions
        else "正文校对由独立任务处理；paragraph_revisions 必须返回空数组，不得尝试修正文段。"
    )
    system = COACH_ROLE_CONTRACT + "当前作业是结构化会议理解，遵循下列 JSON 输出契约。" + "".join(
        (
            "你是中文会议实时理解引擎。只依据输入中的会议原话返回一个 JSON 对象，不要输出 Markdown。",
            "不得用关键词匹配、常识补全或猜测生成决定、待办、风险、问题或追问；没有充分证据时返回空数组或 null。",
            "source_track 是采集来源；system_audio/remote_mix 通常是电脑中对方的混音，microphone/self_or_room 可能是用户本人也可能是同处一室的人，归因必须保守。",
            "semantic_windows 是从原始段落派生的理解窗口，只用于理解上下文；所有证据 ID 仍必须从 new_paragraphs 或 context_paragraphs 的 id 中复制。",
            "trigger_type=delta 表示新转写增量；task_due 表示持久事项到期复核；user_request 表示用户主动请求；answer_ready 表示快速回答已经可见，只需做第二阶段补强。",
            "task_due 没有新段落时只能基于持久事项和旧证据复核状态，不得假造进展或默认生成新的强提醒。",
            "user_request 必须直接回应 user_request 的授权范围；需要更多证据时只能引用输入或受控检索返回的原文。",
            revision_rule,
            "state_changes.operation 只能是 add、update、resolve、noop，正式变更必须携带可逐字核验的证据 ID 和原话。",
            "输出字段固定且必须全部存在：paragraph_revisions、topic_update、state_changes、follow_up。",
            "无段落修正时 paragraph_revisions 必须是 []；无状态变更时 state_changes 必须是 []。",
            "无主题变更时 topic_update 必须是 null，不得返回 noop 对象。",
            "无值得追问的问题时 follow_up 必须是 null，不得返回 [] 或空对象。",
            "follow_up.urgency 必须是 low、medium、high 之一，不得为 null。",
            "state_changes.type 必须是 decision、action_item、risk、open_question 之一；",
            "topic_update.operation 只能是 add 或 update。",
            "所有证据 ID 和修正 target_id 必须从输入 paragraph id 原样复制。",
        )
    )
    payload = {
        "state_revision": request.state_revision,
        "trigger_type": request.trigger_type,
        "work_item_id": request.work_item_id,
        "user_request": request.user_request,
        "new_paragraphs": [item.to_prompt_dict() for item in request.new_paragraphs],
        "context_paragraphs": [item.to_prompt_dict() for item in request.context_paragraphs],
        "semantic_windows": [item.to_prompt_dict() for item in request.semantic_windows],
        "rolling_state": request.rolling_state,
        "glossary": list(request.glossary),
        "meeting_goal": request.meeting_goal,
        "participant_role": request.participant_role,
        "focus_points": list(request.focus_points),
        "allow_paragraph_revisions": request.allow_paragraph_revisions,
        "output_contract": _intelligence_output_contract(),
    }
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        },
    ]


def parse_realtime_intelligence_response(
    content: Any,
    *,
    request: RealtimeIntelligenceRequest,
) -> RealtimeIntelligenceResponse:
    if not isinstance(request, RealtimeIntelligenceRequest):
        raise TypeError("request must be a RealtimeIntelligenceRequest")
    payload = _decode_json_object(content)
    allowed_top_level = {
        "paragraph_revisions",
        "topic_update",
        "state_changes",
        "follow_up",
    }
    unexpected = set(payload) - allowed_top_level
    if unexpected:
        raise IntelligenceResponseValidationError(
            f"response contains unsupported fields: {', '.join(sorted(unexpected))}"
        )

    raw_revisions = _required_array(payload.get("paragraph_revisions"), "paragraph_revisions")
    raw_changes = _required_array(payload.get("state_changes"), "state_changes")
    if raw_revisions and not request.allow_paragraph_revisions:
        raise IntelligenceResponseValidationError(
            "paragraph_revisions must be empty because transcript correction is handled independently"
        )
    revisions = tuple(
        _parse_paragraph_revision(value, request=request, index=index) for index, value in enumerate(raw_revisions)
    )
    target_ids = [item.target_id for item in revisions]
    if len(set(target_ids)) != len(target_ids):
        raise IntelligenceResponseValidationError("paragraph revision targets must be unique")

    topic_update = _parse_topic_update(payload.get("topic_update"), request=request)
    changes = tuple(_parse_state_change(value, request=request, index=index) for index, value in enumerate(raw_changes))
    identities = [(item.kind, item.item_id, item.operation) for item in changes]
    if len(set(identities)) != len(identities):
        raise IntelligenceResponseValidationError("state changes must not be duplicated")
    follow_up = _parse_follow_up(payload.get("follow_up"), request=request)
    return RealtimeIntelligenceResponse(
        paragraph_revisions=revisions,
        topic_update=topic_update,
        state_changes=changes,
        follow_up=follow_up,
    )


def realtime_intelligence_idempotency_key(request: RealtimeIntelligenceRequest) -> str:
    canonical = {
        "role_contract_version": COACH_ROLE_CONTRACT_VERSION,
        "state_revision": request.state_revision,
        "trigger_type": request.trigger_type,
        "work_item_id": request.work_item_id,
        "user_request": request.user_request,
        "new_paragraphs": [item.to_prompt_dict() for item in request.new_paragraphs],
        "context_paragraphs": [item.to_prompt_dict() for item in request.context_paragraphs],
        "semantic_windows": [item.to_prompt_dict() for item in request.semantic_windows],
        "rolling_state": request.rolling_state,
        "glossary": list(request.glossary),
        "meeting_goal": request.meeting_goal,
        "participant_role": request.participant_role,
        "focus_points": list(request.focus_points),
        "allow_paragraph_revisions": request.allow_paragraph_revisions,
    }
    private_identity = json.dumps(
        {"meeting_id": request.meeting_id, **canonical},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(private_identity.encode("utf-8")).hexdigest()
    return f"realtime-intelligence:{digest[:40]}"


def realtime_intelligence_batch_id(request: RealtimeIntelligenceRequest) -> str:
    """Return a stable identity for one bounded incremental input batch."""

    canonical = {
        "meeting_id": request.meeting_id,
        "state_revision": request.state_revision,
        "trigger_type": request.trigger_type,
        "work_item_id": request.work_item_id,
        "new_paragraph_ids": [item.id for item in request.new_paragraphs],
        "context_paragraph_ids": [item.id for item in request.context_paragraphs],
        "semantic_window_ids": [item.id for item in request.semantic_windows],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"llm-first-batch:{digest[:40]}"


def _batch_evidence(request, evidence_hash):
    paragraphs = list(request.new_paragraphs or request.context_paragraphs)
    evidence_scope = "new_delta" if request.new_paragraphs else "current_context"
    overall_evidence = {
        "segment_ids": [paragraph.id for paragraph in paragraphs],
        "quote": paragraphs[0].text[:1_000] if paragraphs else "",
        "state_revision": request.state_revision,
        "evidence_hash": str(evidence_hash or "") or None,
        "scope": evidence_scope,
    }
    return overall_evidence

def build_llm_first_event_context(
    *,
    request: RealtimeIntelligenceRequest,
    response: RealtimeIntelligenceResponse,
    job_id: str,
    batch_id: str,
    provider: str,
    model: str,
    evidence_hash: str | None = None,
) -> dict[str, Any]:
    """Build durable provenance shared by every formal realtime AI event.

    The context intentionally contains bounded evidence references rather than
    the full transcript. Event readers can use the segment ids and quote while
    the canonical transcript remains the source of truth.
    """

    normalized_job_id = _required_text(job_id, "job_id", maximum=240)
    normalized_batch_id = _required_text(batch_id, "batch_id", maximum=240)
    normalized_provider = _required_text(provider, "provider", maximum=160)
    normalized_model = _required_text(model, "model", maximum=160)
    # Delta jobs normally carry fresh paragraphs. Explicit user requests are
    # snapshot reads and deliberately carry no ``new_paragraphs``; use their
    # bounded context window as evidence without relabelling it as new speech.
    overall_evidence = _batch_evidence(request, evidence_hash)
    topic_evidence = (
        {
            "segment_ids": list(response.topic_update.evidence_segment_ids),
            "quote": response.topic_update.evidence_quote,
        }
        if response.topic_update is not None
        else None
    )
    follow_up_evidence = (
        {
            "segment_ids": list(response.follow_up.evidence_segment_ids),
            "quote": response.follow_up.evidence_quote,
        }
        if response.follow_up is not None
        else None
    )
    return {
        "schema_version": "llm_first_formal_event_context.v1",
        "source": "llm_first",
        "job_id": normalized_job_id,
        "batch_id": normalized_batch_id,
        "provider": normalized_provider,
        "model": normalized_model,
        "llm_called": True,
        "llm_call_status": "called",
        "evidence": overall_evidence,
        "topic_evidence": topic_evidence,
        "follow_up_evidence": follow_up_evidence,
    }


def dynamic_output_token_limit(input_characters: int) -> int:
    characters = max(0, int(input_characters))
    estimate = 512 + (characters * 1.25)
    rounded = int(math.floor((estimate / 256) + 0.5) * 256)
    return min(4_096, max(768, rounded))
