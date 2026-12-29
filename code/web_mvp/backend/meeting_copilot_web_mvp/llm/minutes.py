"""Structured minutes and their escaped Markdown projection."""

from __future__ import annotations

import json
import re
from typing import Any

from .adapters import _completion_token_parameter, _reasoning_compatibility_parameters
from .config import LlmConfig, _log
from .execution import _call_with_retry, _strip_json_fences, _usage_record
from .transport import LlmClient, _configured_httpx_client


MINUTES_PROMPT_VERSION = "web_mvp.minutes.v2"

_MINUTES_SYSTEM_PROMPT = (
    "你是中文技术会议纪要生成器。基于转写，输出结构化纪要 JSON："
    "{\"background\": str, \"decisions\": [str], \"action_items\": [{\"item\":str,\"owner\":str,\"deadline\":str}], "
    "\"risks\": [str], \"open_questions\": [str], \"evidence_quotes\": [str]}。"
    "evidence_quotes 必须来自转写原文。输入可能包含 ASR 错字、同音字和断句错误；"
    "按全文出现顺序核对同一对象、同一属性的问答。后续明确更正或澄清应更新对应事实，"
    "替代此前的歧义；若紧接该明确命题的是明确肯定或否定短答，可确认或否定该命题，"
    "但不能确认其他选项或扩大范围。"
    "将已确认事实写入 background，不因前文曾以疑问形式提出就继续列为 open_questions；"
    "evidence_quotes 应包含实际完成闭环的澄清或答复原话，不能只引用此前的歧义问题。"
    "事实被确认不等于作出决策或行动承诺；仅明确作出的决策写入 decisions，"
    "仅明确约定的行动写入 action_items，不将建议或待讨论方案写成承诺。"
    "不同对象、含糊指代、无法确定短答归属或后续仍有矛盾时，"
    "保留需要核实的具体问题，不用最近一句无条件覆盖前文，也不推断未说出的数值、单位或责任。"
    "如果负责人姓名只以孤立短句出现，或与相邻句语义断裂，不要猜测或直接确认为真实姓名，"
    "owner 填'待确认'，并在 open_questions 中说明需要核对原音。"
    "其他未确认信息也标'待确认'。禁止编造。无内容时返回空数组。"
)


def _plain_minutes_text(value: Any, field: str, *, max_length: int = 1000) -> str:
    if not isinstance(value, str):
        raise ValueError(f"minutes field {field} must be a string")
    normalized = " ".join(value.split())
    if len(normalized) > max_length:
        raise ValueError(f"minutes field {field} exceeds {max_length} characters")
    return normalized


def _minutes_string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError(f"minutes field {field} must be a bounded array")
    result: list[str] = []
    for index, item in enumerate(value):
        text = _plain_minutes_text(item, f"{field}[{index}]")
        if text and text not in result:
            result.append(text)
    return result


def _normalize_minutes_payload(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("minutes response must be a JSON object")
    background = _plain_minutes_text(value.get("background", ""), "background", max_length=4000)
    decisions = _minutes_string_list(value.get("decisions", []), "decisions")
    risks = _minutes_string_list(value.get("risks", []), "risks")
    open_questions = _minutes_string_list(value.get("open_questions", []), "open_questions")
    evidence_quotes = _minutes_string_list(value.get("evidence_quotes", []), "evidence_quotes")
    raw_actions = value.get("action_items", [])
    if not isinstance(raw_actions, list) or len(raw_actions) > 100:
        raise ValueError("minutes field action_items must be a bounded array")
    action_items: list[dict[str, str]] = []
    for index, raw_action in enumerate(raw_actions):
        if not isinstance(raw_action, dict):
            raise ValueError(f"minutes field action_items[{index}] must be an object")
        item = _plain_minutes_text(raw_action.get("item", ""), f"action_items[{index}].item")
        if not item:
            raise ValueError(f"minutes field action_items[{index}].item must not be empty")
        owner = _plain_minutes_text(
            raw_action.get("owner") or "待确认",
            f"action_items[{index}].owner",
        )
        deadline = _plain_minutes_text(
            raw_action.get("deadline") or "待确认",
            f"action_items[{index}].deadline",
        )
        normalized_action = {"item": item, "owner": owner, "deadline": deadline}
        if normalized_action not in action_items:
            action_items.append(normalized_action)
    if not any((background, decisions, action_items, risks, open_questions, evidence_quotes)):
        raise ValueError("minutes response contains no usable content")
    return {
        "background": background,
        "decisions": decisions,
        "action_items": action_items,
        "risks": risks,
        "open_questions": open_questions,
        "evidence_quotes": evidence_quotes,
    }


def _escape_minutes_markdown(value: str) -> str:
    return re.sub(r"([\\`*_\[\]<>#])", r"\\\1", value)


def _minutes_to_markdown(m: dict[str, Any]) -> str:
    lines = ["# 会议纪要", "", f"## 背景\n{_escape_minutes_markdown(m['background'])}", ""]
    lines.append("## 已确认决策")
    for d in m["decisions"]:
        lines.append(f"- {_escape_minutes_markdown(d)}")
    lines.append("\n## 行动项")
    for a in m["action_items"]:
        lines.append(
            f"- {_escape_minutes_markdown(a['item'])} "
            f"(owner: {_escape_minutes_markdown(a['owner'])}, "
            f"deadline: {_escape_minutes_markdown(a['deadline'])})"
        )
    lines.append("\n## 风险")
    for risk in m["risks"]:
        lines.append(f"- {_escape_minutes_markdown(risk)}")
    lines.append("\n## 未闭环问题")
    for q in m["open_questions"]:
        lines.append(f"- {_escape_minutes_markdown(q)}")
    lines.append("\n## 证据片段")
    for e in m["evidence_quotes"]:
        lines.append(f"> {_escape_minutes_markdown(e)}")
    return "\n".join(lines)


def build_minutes_json(
    transcript_text: str,
    config: LlmConfig,
    client: LlmClient | None = None,
    *,
    durable: bool = False,
) -> tuple[dict[str, Any], dict[str, int], bool]:
    """Generate structured minutes (parsed JSON dict) via LLM. Degrades gracefully.
    Returns (parsed_dict, usage_record, degraded)."""
    client = client or _configured_httpx_client(config)
    body = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": _MINUTES_SYSTEM_PROMPT},
            {"role": "user", "content": transcript_text},
        ],
        "temperature": 0,
        "reasoning_effort": "low",
        **_reasoning_compatibility_parameters(config),
        **_completion_token_parameter(config, 1_024),
    }
    headers = {"Authorization": f"Bearer {config.api_key}", "Content-Type": "application/json"}
    url = f"{config.base_url}/v1/chat/completions"
    _log.info("minutes.call.start", model=config.model)
    try:
        data = _call_with_retry(client, url, headers, body, config.timeout_seconds,
                                retries=0 if durable else config.max_retries)
        content = data["choices"][0]["message"]["content"]
        parsed = _normalize_minutes_payload(json.loads(_strip_json_fences(content)))
        usage = data.get("usage", {})
    except Exception as exc:
        if durable:
            raise
        _log.error("minutes.call.failed", error=str(exc), exc_info=True)
        return {}, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}, True
    usage_record = _usage_record(usage)
    _log.info("minutes.call.end", tokens=usage_record["total_tokens"])
    return parsed, usage_record, False


def build_minutes(
    transcript_text: str,
    config: LlmConfig,
    client: LlmClient | None = None,
) -> tuple[str, dict[str, int], bool]:
    """Generate post-meeting minutes (Markdown) via LLM. Degrades gracefully."""
    markdown, _structured, usage, degraded = build_minutes_artifact(
        transcript_text,
        config,
        client,
    )
    return markdown, usage, degraded


def build_minutes_artifact(
    transcript_text: str,
    config: LlmConfig,
    client: LlmClient | None = None,
    *,
    durable: bool = False,
) -> tuple[str, dict[str, Any], dict[str, int], bool]:
    """Generate one structured minutes artifact and its Markdown projection."""
    parsed, usage, degraded = build_minutes_json(transcript_text, config, client, durable=durable)
    if degraded:
        return "", {}, usage, True
    return _minutes_to_markdown(parsed), parsed, usage, False
