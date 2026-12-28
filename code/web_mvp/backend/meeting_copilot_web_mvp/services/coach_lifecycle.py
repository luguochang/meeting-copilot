from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

from meeting_copilot_web_mvp.coach_lifecycle import is_deep_answer_coach_decision
from meeting_copilot_web_mvp.realtime_intelligence import CoachCandidateEvent, RealtimeIntelligenceRequest

from .coach_constants import (
    _COACH_CANDIDATE_PRIORITIES,
    _COACH_EPISODE_DESCRIPTOR_KEYS,
    _COACH_EPISODE_DESCRIPTOR_TIME_KEYS,
)


def _pi_lifecycle_resolution_signal(
    request: RealtimeIntelligenceRequest,
    previous_intervention: Mapping[str, Any],
) -> bool:
    """Recognize fresh, substantive closure evidence for one active Pi card.

    People rarely say the literal ``已解决`` after answering a coach card.
    Keep that explicit path for compatibility, but also accept a natural
    answer when it supplies at least two independently useful facts (for
    example owner + deadline, or owner + validation) and addresses the old
    card's material topic.  A generic completion sentence or an unrelated
    module must never wake the Provider.
    """

    if not request.new_paragraphs or not isinstance(previous_intervention, Mapping):
        return False
    if is_deep_answer_coach_decision(previous_intervention):
        return False
    fresh_text = _coach_closure_fresh_text(previous_intervention, request)
    if not fresh_text:
        return False
    if re.search(
        r"(?:尚未|仍未|还未|还没|没有|未能|无法|不能|没法|不会|未|没).{0,12}"
        r"(?:完成|通过|满足|解决|确认|明确|验证|验收|具备|落实|达标)"
        r"|(?:仍|还|尚)(?:然)?(?:需要|待)(?:确认|解决|验证|验收|复核)"
        r"|(?:条件|问题|风险|负责人).{0,8}(?:未定|待定|待确认|未解决)"
        r"|不(?:满足|具备|达标|通过|确定|明确|成立)",
        fresh_text,
    ):
        return False
    closure_terms = _coach_closure_terms()
    prior_text = " ".join(
        str(previous_intervention.get(key) or "")
        for key in ("title", "recommendation", "say_this", "reason", "why_now", "evidence_quote")
    ).casefold()
    previous_quote = str(previous_intervention.get("evidence_quote") or "").strip()
    # FunASR can emit the same endpoint twice while an utterance boundary is
    # being reconciled. Re-running lifecycle closure on an identical quote
    # would hide the still-open card before the participant has supplied an
    # owner/deadline answer. Require genuinely new evidence for the refresh.
    compact_fresh_text = "".join(fresh_text.split())
    compact_previous_quote = "".join(previous_quote.casefold().split())
    if previous_quote and compact_fresh_text == compact_previous_quote:
        return False
    topic_matches = _coach_closure_topic_matches(prior_text, fresh_text)
    if not topic_matches:
        return False
    detail_classes = _coach_closure_detail_count(fresh_text)

    # Explicit closure keeps the historical behavior: one concrete detail is
    # enough, provided the detail is tied to this card's topic.
    explicit_closure = any(term in fresh_text for term in closure_terms)
    if explicit_closure:
        return detail_classes >= 1

    # Natural answers need two classes to avoid firing on a single vague fact.
    return detail_classes >= 2


def _coach_closure_fresh_text(previous_intervention, request):
    previous_ids = {str(value) for value in previous_intervention.get("evidence_segment_ids") or []}
    fresh_text = " ".join(
        str(paragraph.text or "").strip()
        for paragraph in request.new_paragraphs
        if paragraph.id not in previous_ids and str(paragraph.text or "").strip()
    ).casefold()
    return fresh_text


def _coach_closure_topic_matches(prior_text, fresh_text):
    # If the old card names a concrete topic, require a modest lexical overlap
    # so an unrelated completed task cannot close it.  Chinese text is not
    # whitespace-tokenized, therefore compare bounded material terms instead
    # of attempting a general tokenizer.
    material_terms = tuple(
        term
        for term in (
            "监控",
            "回滚",
            "压测",
            "安全",
            "验收",
            "测试",
            "发布",
            "上线",
            "交付",
            "阈值",
            "标准",
            "截止",
            "条件",
            "下一步",
        )
        if term in prior_text
    )
    topic_matches = not material_terms or any(term in fresh_text for term in material_terms)
    return topic_matches


def _coach_closure_detail_count(fresh_text):

    # These signals deliberately describe different kinds of closure.  Merely
    # mentioning "负责人" or "今天" is insufficient; there must be an
    # assignment/action, a concrete time bound, or a verification/control step.
    owner_signal = bool(
        re.search(
            r"(?:由|让|请由)[^，。；;]{1,32}(?:负责|修改|复核|跟进|处理|确认)"
            r"|(?:负责人|责任人)(?:是|为|定为|改为)[^，。；;]{1,24}"
            r"|(?:负责人|责任人|值班负责人)[^，。；;]{0,20}(?:负责|修改|复核|跟进|处理|确认)"
            r"|(?:我|本人)(?:来|会|将)?(?:负责|复核|跟进|处理|确认)",
            fresh_text,
        )
    )
    deadline_signal = bool(
        re.search(
            r"(?:截止|期限|日期|今天|明天|后天|本周|下周|周[一二三四五六日天]|"
            r"星期[一二三四五六日天]).{0,24}(?:前|后|之前|以后|完成|修改|处理|确认|复核|验收)?"
            r"|(?:上午|中午|下午|晚上|凌晨)?[一二三四五六七八九十两0-9]{1,3}点"
            r"(?:半|[一二三四五六七八九十0-9]{1,3}分)?(?:前|后|之前|以后)?",
            fresh_text,
        )
    )
    validation_signal = bool(
        re.search(
            r"(?:验收|验证|复核|复盘|检查|确认|测试|压测|安全测试|通过|不受影响|"
            r"符合|达标).{0,20}(?:完成|通过|确认|复核|验收|不受影响|达标)?",
            fresh_text,
        )
    )
    control_signal = bool(
        re.search(
            r"(?:阈值|门槛|标准|指标|回滚|回退|下一步|条件).{0,24}"
            r"(?:设为|调整|修改|确认|明确|满足|具备|保留|执行|完成|通过)",
            fresh_text,
        )
    )
    detail_classes = sum((owner_signal, deadline_signal, validation_signal, control_signal))
    return detail_classes


def _coach_closure_terms():
    closure_terms = (
        "已经解决",
        "已解决",
        "问题解决",
        "已经明确",
        "已明确",
        "已经补齐",
        "已补齐",
        "已经完成",
        "已完成",
        "已经通过",
        "已通过",
        "已经确认",
        "已确认",
        "已经关闭",
        "已关闭",
    )
    return closure_terms


def _partition_coach_candidates(
    detected: tuple[CoachCandidateEvent, ...],
    *,
    candidate_payloads: Mapping[str, Mapping[str, Any]],
    cooled_episode_priorities: Mapping[str, int],
) -> tuple[tuple[CoachCandidateEvent, ...], tuple[str, ...]]:
    """Suppress only same-episode candidates that cannot raise priority."""

    eligible: list[CoachCandidateEvent] = []
    suppressed: list[str] = []
    for candidate in detected:
        payload = candidate_payloads.get(candidate.candidate_key, {})
        episode_id = str(payload.get("episode_id") or candidate.candidate_key)
        priority = int(payload.get("candidate_priority") or _COACH_CANDIDATE_PRIORITIES[candidate.event_type])
        prior_priority = cooled_episode_priorities.get(episode_id)
        if prior_priority is not None and priority <= int(prior_priority):
            suppressed.append(candidate.candidate_key)
        else:
            eligible.append(candidate)
    return tuple(eligible), tuple(suppressed)


def _coach_episode_descriptors_for_reservation(
    candidate_payloads: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Keep missing timestamps from turning a valid Pi attempt into silence."""

    return [
        {key: item.get(key) for key in _COACH_EPISODE_DESCRIPTOR_KEYS}
        for item in candidate_payloads
        if all(item.get(key) is not None for key in _COACH_EPISODE_DESCRIPTOR_TIME_KEYS)
    ]


def _coach_decision_timing_envelope(
    coach_result: Mapping[str, Any],
    *,
    fallback_started_at_ms: int,
    fallback_completed_at_ms: int,
) -> dict[str, int | float | None]:
    """Return one auditable wall-clock chain without fabricating first-token data."""

    raw_timing = coach_result.get("timings")
    if not isinstance(raw_timing, Mapping):
        raw_metrics = coach_result.get("agent_metrics")
        raw_timing = raw_metrics.get("timings") if isinstance(raw_metrics, Mapping) else {}
    if not isinstance(raw_timing, Mapping):
        raw_timing = {}

    def non_negative(value: Any) -> float | None:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return None
        normalized = float(value)
        if not math.isfinite(normalized) or normalized < 0:
            return None
        return normalized

    timing_clock_is_wall, started, completed = _observed_coach_decision_window(
        raw_timing,
        non_negative,
        fallback_started_at_ms,
        fallback_completed_at_ms,
    )
    first_token_number = non_negative(raw_timing.get("first_token_at_ms")) if timing_clock_is_wall else None
    first_token = int(first_token_number) if first_token_number is not None else None
    if first_token is not None and not started <= first_token <= completed:
        first_token = None
    ttft_ms = non_negative(coach_result.get("ttft_ms"))
    decision_latency_ms = non_negative(coach_result.get("decision_latency_ms"))
    if ttft_ms is not None and decision_latency_ms is not None and ttft_ms > decision_latency_ms:
        ttft_ms = None
    return {
        "created_at_ms": started,
        "first_token_at_ms": first_token,
        "completed_at_ms": completed,
        "projected_at_ms": None,
        "dropped_at_ms": None,
        "ttft_ms": float(ttft_ms) if ttft_ms is not None else None,
        "decision_latency_ms": (float(decision_latency_ms) if decision_latency_ms is not None else None),
    }


def _observed_coach_decision_window(
    raw_timing,
    non_negative,
    fallback_started_at_ms,
    fallback_completed_at_ms,
):
    timing_clock_is_wall = raw_timing.get("clock") == "unix_epoch_ms"
    observed_started_number = non_negative(raw_timing.get("started_at_ms")) if timing_clock_is_wall else None
    observed_completed_number = non_negative(raw_timing.get("completed_at_ms")) if timing_clock_is_wall else None
    observed_started = int(observed_started_number) if observed_started_number is not None else None
    observed_completed = int(observed_completed_number) if observed_completed_number is not None else None
    started = observed_started if observed_started is not None else max(0, int(fallback_started_at_ms))
    completed = observed_completed if observed_completed is not None else max(started, int(fallback_completed_at_ms))
    completed = max(started, completed)
    return timing_clock_is_wall, started, completed
