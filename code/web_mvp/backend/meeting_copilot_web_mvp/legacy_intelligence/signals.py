from __future__ import annotations

import re
from typing import Sequence

from meeting_copilot_web_mvp.realtime_answer_copilot import question_admission_rejection

from .paragraphs import IntelligenceParagraph
from .rules import _COACH_EXECUTION_GAP_RESOLVED_RE, _COACH_EXPLICIT_EXECUTION_GAP_RE


def _resolved_objection_signal(text: str) -> bool:
    """Recognize a concern that the latest sentence explicitly closes."""

    return bool(
        re.search(
            r"(?:担心|反对|异议|问题).{0,48}(?:已|已经|全部|逐条).{0,36}(?:验证|记录|解决|确认|关闭|通过|达到)",
            text,
        )
    )


def _resolved_prior_state_signal(text: str) -> bool:
    """Recognize a newer evidence-backed update that explicitly closes old uncertainty."""

    return bool(
        re.search(
            r"(?:新|最新).{0,24}(?:报告|证据|结果).{0,72}(?:旧|此前).{0,36}(?:状态|结论|记录)?.{0,16}(?:关闭|更新|失效|取代)",
            text,
        )
    )


def _direct_question_tail(text):
    without_subordinate_questions = re.sub(
        r"(?:看看|看一看|查看|了解|确认|调查|分析|研究|讨论|评估|梳理|观察|记录|决定|判断)"
        r".{0,12}(?:为什么|怎么|什么时候|谁来|谁负责|能否|有没有|是不是|可不可以)",
        "",
        text,
    )
    if any(
        term in without_subordinate_questions
        for term in (
            "请问",
            "为什么",
            "怎么",
            "什么时候",
            "谁来",
            "谁负责",
            "能否",
            "有没有",
            "是不是",
            "可不可以",
        )
    ):
        return True
    if re.search(r"吗(?:[\s。！!，,；;]|$)", text):
        return True

    # ``达到阈值后再决定是否/要不要扩大`` states the next decision rule;
    # nobody is asking the user a pending question. Treating every ``是否`` or
    # ``要不要`` as an interrogative wastes a Provider call and can manufacture
    # low-value coaching after a complete experiment or plan.
    without_subordinate_whether = re.sub(
        r"(?:决定|确认|评估|判断|验证|考虑|讨论|研究|检查|测试)(?:是否|要不要)",
        "",
        without_subordinate_questions,
    )
    return "是否" in without_subordinate_whether or "要不要" in without_subordinate_whether

def _pending_question_signal(text: str) -> bool:
    """Recognize a direct question without routing subordinate ``whether`` clauses."""

    rejection = question_admission_rejection(text)
    if rejection is not None and rejection != "no_question_boundary":
        return False
    # Keep the existing bounded owner/deadline/gap requests below, while making
    # explicit quotes, self-answers and fragments equally ineligible in Fast
    # and Pi. A rejected question does not suppress independent risk candidates.
    if any(mark in text for mark in ("?", "？")):
        return True

    # Chinese ASR commonly drops the final question particle and leaves a
    # request tail such as ``还缺什么`` or ``我还缺少``.  Treat only this
    # bounded tail as a pending question; it is a high-signal request for the
    # coach to identify the missing owner/condition, not a generic mention of
    # a missing field in the meeting history.
    if re.search(r"(?:还缺什么|缺少什么|缺什么|还缺少)(?:[。！？!?，,；;]|$)", text):
        return True

    # ASR finals often omit terminal punctuation. An imperative request to
    # resolve an owner or deadline is still pending even though ``确认`` also
    # introduces subordinate research descriptions below.
    if re.search(
        r"(?:麻烦|请(?:你|您|大家)?|我们(?:还|也)?需要|需要).{0,8}确认.{0,20}"
        r"(?:谁(?:来)?(?:负责|处理)|什么时候(?:完成|交付|上线|给出结果)?)",
        text,
    ):
        return True

    # Statements such as ``再看看其他团队怎么做`` describe a research step;
    # they do not ask the listener a question. Remove the bounded subordinate
    # clause before checking question words without terminal punctuation.
    return _direct_question_tail(text)


def _future_commitment_signal(text: str) -> bool:
    """Recognize an actual future commitment, not discussion about a date."""

    # Remove the whole negated prediction. Removing only ``不一定`` would leave
    # ``周五上线`` behind and accidentally turn uncertainty into a commitment.
    routed = re.sub(
        r"(?:不一定|未必|不见得|不能确定|无法确定|还不能确定|尚不能确定)"
        r".{0,24}(?:上线|交付|发布|完成|截止|开工|落地)",
        "",
        text,
    )
    routed = re.sub(
        r"(?:不想|不愿|不打算|不能|无法|尚未|还没有|还没|没有|未能|暂不)"
        r".{0,12}(?:明确|确定|承诺|保证|上线|交付|发布|截止)",
        "",
        routed,
    )
    routed = re.sub(
        r"(?:不|未)(?:明确|确定|承诺|保证|上线|交付|发布)",
        "",
        routed,
    )
    routed = re.sub(
        r"(?:担心|讨论|关注|考虑|评估|提到|回顾|围绕)"
        r".{0,12}(?:上线|交付|发布|截止|日期|时间)",
        "",
        routed,
    )
    time_marker = (
        r"(?:今天|明天|后天|本周|下周|周[一二三四五六日天]|月底|月末|"
        r"\d{1,2}[月日号点]|第[一二三四]季度)"
    )
    action = r"(?:上线|交付|(?<!预)发布|完成|截止|开工|落地)"
    if re.search(r"(?:承诺|保证)", routed):
        return True
    if re.search(
        rf"(?:一定|确定(?!性)(?:要|会|能|将)?).{{0,16}}{action}"
        rf"|{action}.{{0,16}}(?:一定|确定(?!性))",
        routed,
    ):
        return True
    return bool(
        re.search(rf"{time_marker}.{{0,16}}{action}|{action}.{{0,16}}{time_marker}", routed)
    )


def _explicit_execution_gap_signal(text: str) -> bool:
    """Recognize a stated missing execution owner without inventing one.

    ASR often removes punctuation from phrases such as ``还没有指定回滚负责人``.
    This is only a routing signal; Pi must still cite and validate the exact
    evidence before it can produce an intervention.
    """

    match = _COACH_EXPLICIT_EXECUTION_GAP_RE.search(text)
    if match is None:
        return False
    resolution = _COACH_EXECUTION_GAP_RESOLVED_RE.search(text, match.start())
    return resolution is None or resolution.start() <= match.start()


def _current_high_loss_objection_signal(
    paragraphs: Sequence[IntelligenceParagraph],
) -> bool:
    """Keep current first-person safety objections distinct from clarity noise."""

    high_loss_terms = (
        "安全",
        "隐私",
        "合规",
        "数据丢失",
        "丢失数据",
        "丢数据",
        "数据泄露",
        "泄露数据",
        "越权",
        "违法",
        "违规",
    )
    current_terms = ("现在", "当前", "目前", "仍然", "仍", "还", "这次")
    historical_terms = ("之前", "此前", "过去", "曾经", "当时", "原来", "一度")
    for paragraph in paragraphs:
        clauses = re.split(r"[。！？!?；;，,\n]+", paragraph.text.casefold())
        for clause in clauses:
            if _resolved_objection_signal(clause):
                continue
            if not any(term in clause for term in high_loss_terms):
                continue
            if not re.search(
                r"(?:我|我们|我方).{0,20}(?:担心|担忧|顾虑|反对|不能接受|无法接受|不接受|有异议|有问题)",
                clause,
            ):
                continue
            if any(term in clause for term in historical_terms) and not any(
                term in clause for term in current_terms
            ):
                continue
            return True
    return False


def _current_weak_objection_signal(
    paragraphs: Sequence[IntelligenceParagraph],
) -> bool:
    """Ignore weak concerns that are explicitly framed as historical context."""

    historical_terms = (
        "上个月",
        "上周",
        "上次",
        "之前",
        "此前",
        "过去",
        "曾经",
        "当时",
        "原来",
        "一度",
    )
    current_terms = (
        "现在",
        "当前",
        "目前",
        "如今",
        "这次",
        "今天仍",
        "今天还",
        "仍然",
        "依然",
        "还是",
    )
    for paragraph in paragraphs:
        text = paragraph.text.casefold()
        if _resolved_objection_signal(text):
            continue
        for match in re.finditer(r"担心|有问题", text):
            left = text[max(0, match.start() - 48) : match.start()]
            last_historical = max(
                (left.rfind(term) for term in historical_terms),
                default=-1,
            )
            last_current = max(
                (left.rfind(term) for term in current_terms),
                default=-1,
            )
            if last_historical >= 0 and last_historical > last_current:
                continue
            return True
    return False
