"""Alternative approaches with the original confidence and evidence gates."""

from __future__ import annotations

import json
from typing import Any

from .adapters import _completion_token_parameter, _reasoning_compatibility_parameters
from .config import LlmConfig, _log, provider_identifier
from .execution import _call_with_retry, _strip_json_fences, _usage_record
from .transport import LlmClient, _configured_httpx_client


APPROACH_PROMPT_VERSION = "web_mvp.approach_card.v1"
APPROACH_MAX_PER_SESSION = 3
APPROACH_CONFIDENCE_THRESHOLD = 0.7  # stricter than gap cards (≈0.6) — approach advice hallucinates more

_APPROACH_SYSTEM_PROMPT = (
    "你是中文技术会议 Copilot 方案考量生成器。基于会议转写，输出最多 3 条方案考量卡片。"
    "只返回可解析 JSON 数组，每项：{\"card_type\": \"approach.alternative\" 或 \"approach.consideration\", "
    "\"suggestion_text\": str, \"confidence\": 0-1, \"trigger_reason\": str, \"evidence_quote\": str}。"
    "措辞用'是否考虑过/建议确认'，禁止'必须/一定/不可上线'等裁判式表达。"
    "evidence_quote 必须是转写中的原文片段。没有可考量的方案内容时返回空数组 []。"
)


def build_approach_cards(
    transcript_text: str,
    config: LlmConfig,
    client: LlmClient | None = None,
    *,
    durable: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int], bool]:
    """Ask the LLM to produce approach-consideration cards from the transcript.

    Risk gates (stricter than gap cards): confidence >= 0.7, max 3 per session,
    every card must carry an evidence_quote. Returns (cards, usage_record, degraded).
    On persistent LLM failure (after retry), degrades gracefully: returns ([], zeros, True)
    instead of raising — the endpoint stays 200.
    """
    client = client or _configured_httpx_client(config)
    body = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": _APPROACH_SYSTEM_PROMPT},
            {"role": "user", "content": transcript_text},
        ],
        "temperature": 0,
        "reasoning_effort": "low",
        **_reasoning_compatibility_parameters(config),
        **_completion_token_parameter(config, 768),
    }
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    url = f"{config.base_url}/v1/chat/completions"
    _log.info("approach.call.start", model=config.model)
    try:
        data = _call_with_retry(client, url, headers, body, config.timeout_seconds,
                                retries=0 if durable else config.max_retries)
        content = data["choices"][0]["message"]["content"]
        parsed = json.loads(_strip_json_fences(content))
        usage = data.get("usage", {})
    except Exception as exc:
        if durable:
            raise
        _log.error("approach.call.failed", error=str(exc), exc_info=True)
        return [], {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}, True
    usage_record = _usage_record(usage)
    cards = _select_cards(parsed, config, usage_record)
    _log.info("approach.call.end", cards=len(cards), tokens=usage_record["total_tokens"])
    return cards, usage_record, False


def _select_cards(parsed, config, usage_record):
    items = parsed if isinstance(parsed, list) else [parsed]
    cards: list[dict[str, Any]] = []
    provider = provider_identifier(config)
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        confidence = float(item.get("confidence", 0.0))
        evidence_quote = str(item.get("evidence_quote", "")).strip()
        # risk gates: confidence threshold + evidence required
        if confidence < APPROACH_CONFIDENCE_THRESHOLD:
            continue
        if not evidence_quote:
            continue
        card_type = str(item.get("card_type", "approach.consideration"))
        if card_type not in {"approach.alternative", "approach.consideration"}:
            card_type = "approach.consideration"
        cards.append({
            "card_id": f"approach_card_{idx}",
            "card_type": card_type,
            "card_status": "new",
            "schema_name": "ApproachConsiderationV1",
            "suggestion_text": str(item.get("suggestion_text", "")),
            "confidence": confidence,
            "trigger_reason": str(item.get("trigger_reason", "")),
            "evidence_quote": evidence_quote,
            "llm_trace": {
                "provider": provider,
                "model": config.model,
                "prompt_version": APPROACH_PROMPT_VERSION,
                "call_count": 1,
                "retry_count": 0,
                "usage": usage_record,
            },
        })
    return cards[:APPROACH_MAX_PER_SESSION]
