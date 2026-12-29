from __future__ import annotations

import re

from meeting_copilot_web_mvp.coach_skills import BASE_COACH_EVENT_TYPES, SCENE_COACH_EVENT_TYPES

MAX_NEW_PARAGRAPHS = 8
MAX_CONTEXT_PARAGRAPHS = 3
MAX_RETRIEVAL_PARAGRAPHS = 48
MAX_PARAGRAPH_CHARACTERS = 12_000
MAX_ROLLING_STATE_BYTES = 24_000
MAX_GLOSSARY_ITEMS = 100
MAX_GLOSSARY_ITEM_CHARACTERS = 120
MAX_REPAIR_SOURCE_CHARACTERS = 16_000
MAX_SEMANTIC_WINDOWS = 8
MAX_SEMANTIC_WINDOW_CHARACTERS = 16_000
COACH_DISCOURSE_MAX_WINDOW_MS = 90_000
COACH_DISCOURSE_MAX_GAP_MS = 5_000
COACH_DISCOURSE_MAX_PARAGRAPHS = 12
COACH_DISCOURSE_MAX_CHARACTERS = 1_600

_STATE_KINDS = frozenset({"decision", "action_item", "risk", "open_question"})
_STATE_OPERATIONS = frozenset({"add", "update", "resolve", "noop"})
_TOPIC_OPERATIONS = frozenset({"add", "update", "noop"})
_URGENCY_VALUES = frozenset({"low", "medium", "high"})
_ROLLING_STATE_KEYS = frozenset(
    {"topic", "open_items", "summary", "version", "current_answer", "discussion"}
)
_SOURCE_TRACKS = frozenset({"microphone", "system_audio", "unknown"})
_ROLE_HINTS = frozenset({"self_or_room", "remote_mix", "unknown"})
_SEMANTIC_WINDOW_STATUSES = frozenset({"active", "stable"})
_ASR_CORRECTION_STATUSES = frozenset(
    {"unknown", "pending", "processing", "no_change", "changed", "failed_preserved_original"}
)
_COACH_EVENT_TYPES = BASE_COACH_EVENT_TYPES | SCENE_COACH_EVENT_TYPES
_TRIGGER_TYPES = frozenset(
    {"delta", "transcript_delta", "task_due", "user_request", "answer_ready", "discussion_update"}
)

_COACH_MATERIAL_FACT_TERMS = frozenset(
    {
        "p90",
        "p95",
        "p99",
        "qps",
        "sla",
        "slo",
        "安全测试",
        "并发",
        "灰度",
        "回滚",
        "延迟",
        "折扣",
        "版本号",
        "监控",
        "金额",
        "错误率",
        "预算",
        "阈值",
        "门槛",
        "压测",
        "费率",
    }
)
_COACH_PROVISIONAL_ASR_STATUSES = frozenset(
    {"unknown", "pending", "processing", "failed_preserved_original"}
)
_COACH_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:p\s*)?\d+(?:\.\d+)?\s*(?:%|％|ms|毫秒|秒|分钟|小时|天|周|人|个|次|倍|万|千)?",
    re.IGNORECASE,
)
_COACH_CHINESE_NUMBER_RE = re.compile(
    r"(?:百分之|千分之|万分之)[零〇一二两三四五六七八九十百千万亿]+"
    r"|[零〇一二两三四五六七八九十百千万亿]+(?:点[零〇一二两三四五六七八九十]+)?"
    r"(?:毫秒|秒|分钟|小时|天|周|人|次|倍|万|千|并发|qps)",
    re.IGNORECASE,
)
_COACH_CONTEXTUAL_CHINESE_NUMBER_RE = re.compile(
    # Require a numeric relationship. An arbitrary gap made "并发时同一订单"
    # look like an unsupported capacity of one, even across clause boundaries.
    r"(?:并发|qps|错误率|金额|预算|折扣|阈值|门槛|版本号)"
    r"(?:(?:用户数|请求数|数量|数|量|上限|下限|已经|已|达到|可达|超过|最多|至少|"
    r"不超过|不低于|支持|需要|设置为|设为|应为|大约|大概|为|是|约|有)|[\s:=：]){0,4}"
    r"(?P<value>[零〇一二两三四五六七八九十百千万亿]+(?:点[零〇一二两三四五六七八九十]+)?)",
    re.IGNORECASE,
)
_COACH_ASSERTED_ITEM_QUANTITY_RE = re.compile(
    r"(?:共|新增)\s*(?P<value>[零〇一二两三四五六七八九十百千万亿]+(?:项|个))"
)
_COACH_QUANTITY_REFERENCE_RE = re.compile(
    r"(?:这|上述|前述|以上|列出的)(?P<value>(?P<count>\d+|[零〇一二两三四五六七八九十百千万亿]+)(?:项(?:条件)?|个条件))"
)
_COACH_TIME_RE = re.compile(
    r"(?:今天|明天|后天|本周(?:[一二三四五六日天])?|下周(?:[一二三四五六日天])?"
    r"|周[一二三四五六日天]|星期[一二三四五六日天])"
    r"(?:上午|中午|下午|晚上|凌晨)?(?:[一二三四五六七八九十两0-9]{1,3}点(?:半|[一二三四五六七八九十0-9]{1,3}分)?)?(?:前|后|之前|以后)?"
    r"|(?:上午|中午|下午|晚上|凌晨)[一二三四五六七八九十两0-9]{1,3}点(?:半|[一二三四五六七八九十0-9]{1,3}分)?(?:前|后|之前|以后)?"
    r"|\d{1,4}[年/-]\d{1,2}(?:[月/-]\d{1,2}日?)?",
)
_COACH_ORPHAN_LATIN_RE = re.compile(
    r"(?<![A-Za-z])[A-Za-z](?=[\u3400-\u9fff])|(?<=[\u3400-\u9fff])[A-Za-z](?![A-Za-z])"
)
_COACH_OWNER_CONTINUATION_RE = r"(?:并且|而且|同时|然后|另外|此外)"
_COACH_OWNER_ASSIGNMENT_RES = (
    re.compile(
        rf"(?:^|[，。；：,:;\s]|{_COACH_OWNER_CONTINUATION_RE})(?:建议|可以|考虑)?(?:请)?(?:由|让)"
        rf"((?!{_COACH_OWNER_CONTINUATION_RE})[A-Za-z\u3400-\u9fff]"
        rf"(?:(?!{_COACH_OWNER_CONTINUATION_RE})[A-Za-z0-9_.\-\u3400-\u9fff]){{0,19}})(?:来)?负责",
        re.IGNORECASE,
    ),
    re.compile(
        rf"(?:^|[，。；：,:;\s]|{_COACH_OWNER_CONTINUATION_RE})"
        rf"((?!{_COACH_OWNER_CONTINUATION_RE})[A-Za-z\u3400-\u9fff]"
        rf"(?:(?!{_COACH_OWNER_CONTINUATION_RE})[A-Za-z0-9_.\-\u3400-\u9fff]){{0,19}})(?:作为|是|担任)负责人",
        re.IGNORECASE,
    ),
    re.compile(
        r"负责人(?:是|为|定为|改为)"
        r"([A-Za-z\u3400-\u9fff][A-Za-z0-9_.\-\u3400-\u9fff]{0,19})",
        re.IGNORECASE,
    ),
)
_COACH_NEGATIVE_STATE_RE = re.compile(
    r"(?:尚未|还没有|还没|未能|没有|不能|不可以|不要|不建议|不应|不会|并非|不是|未|没|无)"
    r".{0,16}(?:完成|通过|确认|解决|关闭|交付|上线|发布|承诺|确定|定下|评估|验收|校验|测试)"
    r"|(?:尚未定|还没定|未定|没定|待定)"
)
_COACH_POSITIVE_STATE_RE = re.compile(
    r"(?:已经|已).{0,16}(?:完成|通过|确认|解决|关闭|交付|上线|发布|确定|定下|评估|验收|校验|测试)"
)
# Participation checks one predicate at a time; the legacy patterns stay intact.
_PROPOSAL_NEGATIVE_STATE_RE = re.compile(_COACH_NEGATIVE_STATE_RE.pattern.replace(".{0,16}", ".{0,16}?"))
_PROPOSAL_POSITIVE_STATE_RE = re.compile(_COACH_POSITIVE_STATE_RE.pattern.replace(".{0,16}", ".{0,16}?"))
_COACH_OWNER_GAP_RE = re.compile(
    r"(?:(?:谁|哪位|哪个人|何人).{0,16}(?:负责|来(?:改|做|推进|处理)|修改|执行)"
    r"|(?:负责人|责任人).{0,10}(?:是谁|为谁|未定|没定|待定|待确认)"
    r"|由谁.{0,12}(?:负责|修改|处理|推进)?)"
)
_COACH_EXPLICIT_EXECUTION_GAP_RE = re.compile(
    r"(?:(?:尚未|还没有|还没|没有|未|没)(?:指定|明确|确认|敲定|安排)"
    r".{0,20}(?:负责人|责任人|验收人|回滚人|回滚负责人|最终验收人)"
    r"|(?:尚未|还没有|还没|没有|未|没)(?:指定|明确|确认|敲定|安排)?"
    r".{0,8}(?:谁|由谁)(?:来)?(?:负责|修改|改|处理|推进|执行|验收|回滚)"
    r"|(?:谁|由谁)(?:来)?(?:负责|修改|改|处理|推进|执行|验收|回滚)"
    r".{0,8}(?:尚未|还没有|还没|没有|未|没)(?:指定|明确|确认|敲定|安排)?"
    r"|(?:负责人|责任人|验收人|回滚人|回滚负责人|最终验收人)"
    r".{0,6}(?:尚未|还没有|还没|没有|未|没)(?:指定|明确|确认|敲定|安排)"
    r"|(?:负责人|责任人|验收人|回滚人|回滚负责人|最终验收人)"
    r".{0,16}(?:尚未|还没有|还没|没有)?(?:指定|明确|确认|敲定|安排)?"
    r"(?:未定|没定|待定|待明确|待确认|不明确)"
    # ASR commonly preserves the natural phrase "负责人还没有确定" rather
    # than the shorter "负责人未定" form. Keep the negation mandatory here
    # so a positive "负责人确定" statement cannot become a false candidate.
    r"|(?:负责人|责任人|验收人|回滚人|回滚负责人|最终验收人)"
    r".{0,6}(?:尚未|还没有|还没|没有|未|没)(?:指定|明确|确认|敲定|安排)?(?:确定|明确))"
)
_COACH_EXECUTION_GAP_RESOLVED_RE = re.compile(
    r"(?:(?:现在|目前|后来).{0,4})?(?:现已|已经|已).{0,8}(?:指定|明确|确认|敲定|安排)"
    r".{0,20}(?:负责人|责任人|验收人|回滚人|回滚负责人|最终验收人)"
    r"|(?:负责人|责任人|验收人|回滚人|回滚负责人|最终验收人)"
    r".{0,12}(?:(?:现在|目前|后来).{0,4})?(?:现已|已经|已)(?:指定|明确|确认|敲定|安排|为|是)"
)
_COACH_TOPIC_BOUNDARY_RE = re.compile(
    r"(?:[。！？；;!?]+|[，,]?(?:但是|不过|然而|另外|至于|但)(?=[^，,。！？；;!?]))"
)

# Coach provenance is deliberately separate from ``runtime_used``. The latter
# describes execution plumbing; these fields tell event consumers whether the
# visible card was a Pi decision, a direct-intelligence decision, a direct
# fallback, or a protected failure/silence. They are additive so existing job
# payload readers can adopt them independently.
COACH_PROVENANCE_VERSION = "realtime_coach_provenance.v1"
_COACH_ORIGINS = frozenset(
    {"pi", "direct_intelligence", "direct_fallback", "local_reflex"}
)
_COACH_DECISION_STATUSES = frozenset(
    {"intervention", "not_triggered", "protected_silent", "timed_out", "failed", "stale"}
)
COACH_TRIGGER_EVENT_TYPES = frozenset(
    {
        "question_pending",
        "objection_detected",
        "commitment_without_condition",
        "goal_at_risk",
        "monologue_duration",
        "repetition",
        "topic_drift",
        "missing_next_step",
    }
)
_COACH_TRIGGER_PRIORITIES = {
    "question_pending": 100,
    "commitment_without_condition": 95,
    "objection_detected": 90,
    "goal_at_risk": 85,
    "missing_next_step": 80,
    "topic_drift": 75,
    "repetition": 70,
    "monologue_duration": 65,
}
