from __future__ import annotations

from typing import Mapping

from meeting_copilot_web_mvp.coach_skills import normalize_coach_skill_id

from .discourse import (
    _coach_candidate_key,
    _coach_clarity_candidate_specs,
    _coach_episode_candidate_key,
)
from .paragraphs import CoachCandidateEvent
from .request import RealtimeIntelligenceRequest
from .rules import _COACH_TRIGGER_PRIORITIES
from .signals import (
    _current_high_loss_objection_signal,
    _current_weak_objection_signal,
    _explicit_execution_gap_signal,
    _future_commitment_signal,
    _pending_question_signal,
    _resolved_objection_signal,
    _resolved_prior_state_signal,
)


def _objection_candidates(normalized, paragraphs, clarity_specs, candidates):
    objection_strong_terms = ("不同意", "不能接受", "不接受", "不行", "太贵", "反对", "异议")
    objection_weak_terms = ("担心", "有问题")
    objection_is_resolved = _resolved_objection_signal(normalized)
    has_strong_objection = any(term in normalized for term in objection_strong_terms) and not objection_is_resolved
    has_weak_objection = (
        any(term in normalized for term in objection_weak_terms)
        and not objection_is_resolved
        and _current_weak_objection_signal(paragraphs)
    )
    has_current_high_loss_objection = _current_high_loss_objection_signal(paragraphs)
    # A sustained clarity episode already carries weak concerns and discourse
    # connectives as evidence. Explicit rejection and a current first-person
    # high-loss objection remain independently eligible.
    if has_strong_objection or has_current_high_loss_objection or (
        not clarity_specs and has_weak_objection
    ):
        candidates.append(("objection_detected", "新证据出现反对、担忧或不可接受条件。"))


def _commitment_candidates(normalized, candidates):
    condition_terms = ("如果", "只要", "前提", "条件", "之后", "通过后", "确认后", "取决于", "暂定", "目标")
    retrospective_completion = any(
        term in normalized
        for term in (
            "已经完成",
            "已完成",
            "完成了",
            "做完了",
            "已经交付",
            "已交付",
            "已经验证",
            "已验证",
            "已经确认",
            "已确认",
            "已经记录",
            "已记录",
            "已经关闭",
            "已关闭",
        )
    )
    has_future_commitment = _future_commitment_signal(normalized) and not retrospective_completion
    if has_future_commitment and not any(
        term in normalized for term in condition_terms
    ):
        candidates.append(("commitment_without_condition", "日期、结果或责任承诺缺少明确前提。"))
    if _explicit_execution_gap_signal(normalized):
        candidates.append(("missing_next_step", "新证据明确指出执行责任或验收责任尚未闭环。"))


def _drift_candidates(normalized, request, candidates):
    drift_terms = (
        "换个话题",
        "先不讨论",
        "先不说",
        "回头再说",
        "另一个问题",
        "题外话",
        "进入下一个议题",
        "进入下一议题",
        "下一个议题",
        "换到下个议题",
    )
    if any(term in normalized for term in drift_terms):
        open_items = request.rolling_state.get("open_items")
        has_open_items = isinstance(open_items, list) and any(
            isinstance(item, Mapping)
            and str(item.get("status") or "open") in {"open", "carried_over", "unknown"}
            for item in open_items
        )
        if has_open_items or any(term in normalized for term in ("先不讨论", "先不说", "回头再说")):
            candidates.append(("topic_drift", "对话正在显式离开当前议题。"))
        if request.meeting_goal and (has_open_items or any(term in normalized for term in ("先不讨论", "先不说"))):
            candidates.append(("goal_at_risk", "对话转场时会议目标仍可能未覆盖。"))

    # A deterministic routing lead for cross-paragraph contradictions. The
    # Agent still decides whether the terminal event is ``contradiction`` and
    # must cite both the new assertion and the older unresolved evidence.
    certainty_terms = ("已经确认", "已确认", "按已经", "按已", "确定支持", "确认支持")
    unresolved_terms = ("尚未", "还没有", "未完成", "未验证", "只是测试目标", "没有确认", "没确认")
    prior_text = " ".join(
        item.text
        for item in (*request.context_paragraphs, *request.semantic_windows)
    ).casefold()
    if not _resolved_prior_state_signal(normalized) and any(term in normalized for term in certainty_terms) and any(
        term in prior_text for term in unresolved_terms
    ):
        candidates.append(("objection_detected", "新证据的确定性表述可能覆盖了较早的未验证条件。"))


def _skill_and_closing_candidates(request, normalized, candidates):
    skill_id = normalize_coach_skill_id(request.coach_skill_id)
    open_items = request.rolling_state.get("open_items")
    has_open_items = isinstance(open_items, list) and any(
        isinstance(item, Mapping)
        and str(item.get("status") or "open") in {"open", "carried_over", "unknown"}
        for item in open_items
    )
    if skill_id == "decision" and has_open_items and any(
        term in normalized for term in ("直接定", "就定", "不再讨论", "拍板", "采用方案")
    ):
        candidates.append(("commitment_without_condition", "决策正在收口，但仍有未关闭的决策条件。"))
    if skill_id == "project" and has_open_items and any(
        term in normalized for term in ("就先这么安排", "就这么办", "推进", "落地")
    ):
        candidates.append(("missing_next_step", "项目话题正在收口，但仍缺少可执行的下一步。"))
    if skill_id == "interview" and any(
        term in normalized for term in ("很麻烦", "不好用", "不方便", "太慢", "不稳定")
    ):
        candidates.append(("question_pending", "访谈中的问题描述仍缺少具体场景或影响。"))
    if skill_id == "brainstorm" and has_open_items and any(
        term in normalized for term in ("直接做它", "直接做", "马上开发", "就做")
    ) and not any(term in normalized for term in ("原型", "试用", "样本", "采纳率", "指标", "实验")):
        candidates.append(("commitment_without_condition", "方案正在过早收口，仍缺少可验证的最小实验。"))

    closing_terms = (
        "就这样",
        "先到这里",
        "先到这",
        "今天到这里",
        "今天到这",
        "先结束",
        "散会",
    )
    next_step_terms = ("下一步", "负责人", "截止", "什么时候", "谁来", "跟进")
    if any(term in normalized for term in closing_terms) and not any(
        term in normalized for term in next_step_terms
    ):
        candidates.append(("missing_next_step", "对话正在收束，但尚未出现可执行的下一步。"))


def _rank_candidates(candidates, evidence_ids, paragraphs, clarity_specs, request):
    unique: dict[str, CoachCandidateEvent] = {}
    for event_type, reason in candidates:
        unique.setdefault(
            event_type,
            CoachCandidateEvent(
                event_type=event_type,
                evidence_segment_ids=evidence_ids,
                reason=reason,
                candidate_key=_coach_candidate_key(event_type, paragraphs=paragraphs),
            ),
        )
    for event_type, reason, evidence, key_paragraphs in clarity_specs:
        has_prior_evidence = any(item.id not in request.writable_paragraph_ids for item in evidence)
        unique.setdefault(
            event_type,
            CoachCandidateEvent(
                event_type=event_type,
                evidence_segment_ids=tuple(item.id for item in evidence),
                reason=reason,
                candidate_key=(
                    _coach_episode_candidate_key(event_type, anchor=key_paragraphs[0])
                    if has_prior_evidence
                    else _coach_candidate_key(event_type, paragraphs=key_paragraphs)
                ),
            ),
        )
    return tuple(
        sorted(
            unique.values(),
            key=lambda item: (-_COACH_TRIGGER_PRIORITIES[item.event_type], item.event_type),
        )
    )

def realtime_coach_candidate_events(
    request: RealtimeIntelligenceRequest,
) -> tuple[CoachCandidateEvent, ...]:
    """Detect bounded state events before spending a Pi turn.

    This is routing, not semantic advice. The model still decides whether to
    intervene and must pass the evidence validator. Candidate records make the
    trigger auditable and give persistence a stable cooldown identity.
    """

    if not isinstance(request, RealtimeIntelligenceRequest):
        raise TypeError("request must be a RealtimeIntelligenceRequest")
    paragraphs = tuple(
        item
        for item in request.new_paragraphs
        if item.source_track in {"system_audio", "microphone"}
    )
    if not paragraphs:
        return ()
    text = " ".join(item.text for item in paragraphs)
    normalized = text.casefold()
    evidence_ids = tuple(item.id for item in paragraphs)
    candidates: list[tuple[str, str]] = []
    clarity_specs = _coach_clarity_candidate_specs(request)

    if _pending_question_signal(normalized):
        candidates.append(("question_pending", "新证据包含仍可能需要回应的问题。"))

    _objection_candidates(normalized, paragraphs, clarity_specs, candidates)

    _commitment_candidates(normalized, candidates)

    _drift_candidates(normalized, request, candidates)


    _skill_and_closing_candidates(request, normalized, candidates)


    return _rank_candidates(candidates, evidence_ids, paragraphs, clarity_specs, request)
