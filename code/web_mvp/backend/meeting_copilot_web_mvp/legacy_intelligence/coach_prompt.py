from __future__ import annotations

import json

from meeting_copilot_web_mvp.coach_contract import COACH_ROLE_CONTRACT
from meeting_copilot_web_mvp.coach_skills import coach_skill_event_types, coach_skill_prompt
from meeting_copilot_web_mvp.participation_contract import PARTICIPATION_PROFILE, PARTICIPATION_ROLE_CONTRACT

from .candidates import realtime_coach_candidate_events
from .paragraphs import IntelligenceParagraph
from .request import RealtimeIntelligenceRequest
from .rules import _COACH_EVENT_TYPES


def _coach_candidate_evidence_paragraphs(
    request: RealtimeIntelligenceRequest,
) -> tuple[IntelligenceParagraph, ...]:
    """Expose only candidate-referenced retrieval evidence to the direct lane."""

    prompt_ids = {
        item.id for item in (*request.context_paragraphs, *request.new_paragraphs)
    }
    ordered_ids: list[str] = []
    for candidate in realtime_coach_candidate_events(request):
        for paragraph_id in candidate.evidence_segment_ids:
            if paragraph_id not in prompt_ids and paragraph_id not in ordered_ids:
                ordered_ids.append(paragraph_id)
    paragraphs_by_id = request.paragraphs_by_id
    return tuple(
        paragraph
        for paragraph_id in ordered_ids[:8]
        if (paragraph := paragraphs_by_id.get(paragraph_id)) is not None
    )


def should_run_realtime_coach(
    request: RealtimeIntelligenceRequest,
    *,
    requested_runtime: str = "direct",
) -> bool:
    """Gate Pi on a likely coaching moment instead of every microphone turn.

    Pi is useful for stateful decisions, not for paraphrasing ordinary speech.
    The lexical gate is intentionally permissive and only controls whether the
    expensive coach lane runs; ASR and the normal intelligence lane are left
    untouched. System audio remains eligible for the direct lane because it is
    the strongest signal that a remote question or commitment just happened.
    """

    if not isinstance(request, RealtimeIntelligenceRequest):
        raise TypeError("request must be a RealtimeIntelligenceRequest")
    # A user-request trigger is an explicit coaching command and may contain
    # no fresh transcript. It must not be forced through the lexical delta
    # gate, otherwise the production route silently drops valid requests.
    if request.trigger_type in {"user_request", "task_due", "answer_ready", "discussion_update"}:
        return True
    source_tracks = {item.source_track for item in request.new_paragraphs}
    if str(requested_runtime or "direct").strip().lower() == "pi":
        if not source_tracks & {"system_audio", "microphone"}:
            return False
        return bool(realtime_coach_candidate_events(request))
    return "system_audio" in source_tracks


def _coach_system_prompt(request):
    system = COACH_ROLE_CONTRACT + "当前作业是有限实时介入，遵循下列 JSON 输出契约。" + "".join(
        (
            "你是仅服务于软件使用者的实时私人对话教练。只返回 JSON，不要输出 Markdown。",
            "任务不是总结、复盘或重复原话，而是判断刚发生的时刻是否值得立刻给用户一句可说出口的建议。",
            "基础介入类型包括：question_to_user（对方问题尚未完整回答）、commitment_risk（用户可能形成缺少条件的承诺）、",
            "goal_at_risk（用户目标即将被跳过）、contradiction（当前说法与前文存在有损决策的冲突）、",
            "communication_clarity（持续表达出现重复、失焦或缺少结论，此刻需要收束或重组下一句话）。",
            "当前场景技能包可以增加一种受限介入类型；只能使用 output_contract 列出的类型，并严格执行技能包检查项。",
            "communication_clarity 必须由至少两处逐字原话证明持续模式，不能针对单句措辞或 ASR 错字；建议必须给出下一句或具体结构，不得只做批评或泛泛而谈。",
            "system_audio/remote_mix 通常来自电脑中对方的混音；microphone/self_or_room 不能确定就是用户本人。",
            "涉及承诺、立场或责任时，不得仅凭 microphone/self_or_room 归因给用户本人。",
            "correction_status 为 pending、processing 或 failed_preserved_original 时，原话仍是待核实证据；只能建议澄清，不得据此断言负责人、期限、数字、完成状态或技术名词。",
            "但 communication_clarity 可以直接使用持续的 microphone/self_or_room 原话判断当前可听见的表达模式；建议只针对表达本身，不推断说话者身份，也不能仅因身份未确认而保持静默。",
            "candidate_evidence_paragraphs 只包含当前候选引用的极少量较早原话；引用时仍必须复制其 id 和逐字原文。",
            "rolling_state.current_answer 是已经展示的 AI 草答，不要重复或清空它；它不是已确认事实，数字、日期、责任和完成状态仍须由原文证据支持。只在有新价值时补充遗漏、边界、风险或可能追问。",
            "对 communication_clarity 而言，听众抓不住核心观点或错过及时收束结论属于具体损失，只要此刻能用一句下一步表达修正，就具有介入价值。",
            "没有高价值、可执行且仍来得及的介入时 intervention 必须是 null。不要为了显得有帮助而生成提示。",
            "不得猜测说话人身份、公司信息、数字、期限、关键技术名词或用户立场；title、reason 和 recommendation 中的实质事实都必须逐字来自 evidence_quote，不能借用同一引用段落里未逐字引用的其他内容。",
            "recommendation 必须是 8 到 120 个字符的可直接说出口短句；不要写分析过程。",
        )
    ) + coach_skill_prompt(request.coach_skill_id)
    return system

def build_realtime_coach_messages(
    request: RealtimeIntelligenceRequest,
) -> list[dict[str, str]]:
    if not isinstance(request, RealtimeIntelligenceRequest):
        raise TypeError("request must be a RealtimeIntelligenceRequest")
    if request.coach_profile == PARTICIPATION_PROFILE:
        return [
            {"role": "system", "content": COACH_ROLE_CONTRACT + PARTICIPATION_ROLE_CONTRACT +
             "只返回JSON对象intervention或null。有效贡献必须含event_type/title/recommendation/reason/"
             "evidence_segment_ids/evidence_quote/urgency/confidence，及supporting_facts、assumptions。"
             "证据quote必须逐字复制本场段落，资料与转写来源分开。recommendation为8至300字符。"},
            {"role": "user", "content": json.dumps({
                "task": "participation", "intent": request.request_metadata["intent"],
                "topic_id": request.request_metadata["topic_id"],
                "analysis_basis_revision": request.request_metadata["analysis_basis_revision"],
                "user_request": request.user_request, "discussion": request.rolling_state.get("discussion"),
                "new_paragraphs": [item.to_prompt_dict() for item in request.new_paragraphs],
                "context_paragraphs": [item.to_prompt_dict() for item in request.context_paragraphs],
                "document_evidence": list(request.document_evidence),
                "allowed_event_types": sorted(_COACH_EVENT_TYPES),
            }, ensure_ascii=False, separators=(",", ":"))},
        ]
    system = _coach_system_prompt(request)
    candidate_evidence = _coach_candidate_evidence_paragraphs(request)
    payload = {
        "state_revision": request.state_revision,
        "new_paragraphs": [item.to_prompt_dict() for item in request.new_paragraphs],
        "context_paragraphs": [item.to_prompt_dict() for item in request.context_paragraphs],
        "candidate_evidence_paragraphs": [
            item.to_prompt_dict() for item in candidate_evidence
        ],
        "semantic_windows": [item.to_prompt_dict() for item in request.semantic_windows],
        "rolling_state": request.rolling_state,
        "meeting_goal": request.meeting_goal,
        "participant_role": request.participant_role,
        "focus_points": list(request.focus_points),
        "glossary": list(request.glossary),
        "coach_skill_id": request.coach_skill_id,
        "output_contract": {
            "intervention": {
                "event_type": "|".join(sorted(coach_skill_event_types(request.coach_skill_id))),
                "title": "short_string",
                "recommendation": "directly_speakable_string",
                "reason": "short_string",
                "evidence_segment_ids": "non_empty_array: input paragraph ids",
                "evidence_quote": "non_empty verbatim substring of referenced paragraphs",
                "urgency": "low|medium|high",
                "confidence": "number: 0..1",
            },
            "empty_result": {"intervention": None},
        },
    }
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
    ]
