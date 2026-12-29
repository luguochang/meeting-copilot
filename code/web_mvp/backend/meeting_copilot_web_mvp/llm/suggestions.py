"""Suggestion candidates, evidence and transcript correction records."""

from __future__ import annotations

import json
from typing import Any

from ..streaming_llm_provider import provider_idempotency_header_value
from .audit import provider_error_payload
from .adapters import _completion_token_parameter, _reasoning_compatibility_parameters
from .config import LlmConfig, _log, provider_identifier
from .execution import _call_with_retry, _strip_json_fences, _usage_record
from .transport import LlmClient, _configured_httpx_client


PROMPT_VERSION = "web_mvp.suggestion_card.v2"


_SYSTEM_PROMPT = (
    "你是中文技术会议 Copilot 建议生成器。基于证据片段生成一张低打扰建议卡片。"
    "只返回可解析 JSON：{\"suggestion_text\": str, \"confidence\": 0-1, \"trigger_reason\": str, "
    "\"corrected_transcript\": str|null}。corrected_transcript 仅修正同一证据片段中的 ASR 术语和断句错误，"
    "不得新增、删除或改写原意；不需要修正时返回 null。"
    "措辞用'建议确认/是否考虑过'，禁止'必须/一定/不可上线'等裁判式表达。"
)


def _suggestion_request(preview, config, evidence_context):
    user_prompt = json.dumps(
        {
            "gap_rule_id": preview.get("gap_rule_id"),
            "target_type": preview.get("target_type"),
            "trigger_reason": preview.get("suggested_prompt")
            or preview.get("input_summary", ""),
            "evidence_context": evidence_context,
        },
        ensure_ascii=False,
    )
    body = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0,
        "reasoning_effort": "low",
        **_reasoning_compatibility_parameters(config),
        **_completion_token_parameter(config, 512),
    }
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    request_identity = provider_idempotency_header_value(
        preview.get("idempotency_key")
        or preview.get("request_id")
        or preview.get("execution_id")
    )
    if request_identity is not None:
        headers["Idempotency-Key"] = request_identity
    url = f"{config.base_url}/v1/chat/completions"
    return url, headers, body


def _suggestion_card(preview, candidate_id, parsed, evidence_context, provider, model, usage_record):
    return {
        "card_id": f"suggestion_card_{candidate_id}",
        "card_status": "new",
        "schema_name": "SuggestionCardV1",
        "gap_rule_id": preview.get("gap_rule_id"),
        "target_type": preview.get("target_type"),
        "target_id": preview.get("target_id"),
        "suggestion_text": str(parsed.get("suggestion_text", "")),
        "confidence": float(
            parsed.get("confidence", preview.get("candidate_confidence", 0.5))
        ),
        "trigger_reason": str(
            parsed.get("trigger_reason", preview.get("gap_rule_id", ""))
        ),
        "evidence_span_ids": list(preview.get("evidence_span_ids") or []),
        "evidence_spans": list(preview.get("evidence_spans") or []),
        "evidence_context": evidence_context,
        "source_event_ids": list(preview.get("source_event_ids") or []),
        "llm_trace": {
            "provider": provider,
            "model": model,
            "prompt_version": PROMPT_VERSION,
            "call_count": 1,
            "retry_count": 0,
            "usage": usage_record,
        },
    }


def execute_candidate(
    preview: dict[str, Any],
    config: LlmConfig,
    client: LlmClient | None = None,
) -> dict[str, Any]:
    """Call LLM for one suggestion candidate preview; return a run with a real card."""
    client = client or _configured_httpx_client(config)
    evidence_context = str(
        preview.get("evidence_context")
        or preview.get("input_summary", "")
    )
    url, headers, body = _suggestion_request(preview, config, evidence_context)
    candidate_id = str(preview.get("target_candidate_id", ""))
    _log.info("llm.call.start", candidate_id=candidate_id, model=config.model)
    data = _call_with_retry(
        client,
        url,
        headers,
        body,
        config.timeout_seconds,
        retries=max(0, int(config.max_retries)),
    )
    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(_strip_json_fences(content))
    usage_record = _usage_record(data.get("usage", {}))
    provider = provider_identifier(config)
    card = _suggestion_card(preview, candidate_id, parsed, evidence_context, provider, config.model, usage_record)
    run = {
        **preview,
        "run_id": f"asr_llm_execution_run_enabled_{preview.get('execution_id', '')}",
        "run_status": "completed",
        "execution_status": "executed",
        "provider": provider,
        "model": config.model,
        "prompt_version": PROMPT_VERSION,
        "llm_call_status": "called",
        "schema_status": "generated",
        "card_status": "new",
        "cost_status": "estimated",
        "card": card,
        "llm_usage": usage_record,
    }
    transcript_correction = _single_segment_transcript_correction(
        preview,
        corrected_text=parsed.get("corrected_transcript"),
        usage=usage_record,
    )
    if transcript_correction is not None:
        run["transcript_correction"] = transcript_correction
    _log.info(
        "llm.call.end",
        candidate_id=candidate_id,
        tokens=usage_record["total_tokens"],
    )
    return run


def _single_segment_transcript_correction(
    preview: dict[str, Any],
    *,
    corrected_text: Any,
    usage: dict[str, int],
) -> dict[str, Any] | None:
    corrected = str(corrected_text or "").strip()
    evidence_spans = [
        dict(span)
        for span in list(preview.get("evidence_spans") or [])
        if isinstance(span, dict)
    ]
    if not corrected or not evidence_spans:
        return None
    segment_ids = {str(span.get("segment_id") or "").strip() for span in evidence_spans}
    segment_ids.discard("")
    evidence_span_ids = [str(value) for value in list(preview.get("evidence_span_ids") or []) if str(value)]
    segment_batch = {str(value).strip() for value in list(preview.get("segment_batch") or []) if str(value).strip()}
    if len(segment_ids) != 1 or len(evidence_spans) != 1 or len(evidence_span_ids) != 1:
        return None
    segment_id = next(iter(segment_ids))
    if segment_batch and segment_batch != {segment_id}:
        return None
    evidence = evidence_spans[0]
    evidence_span_id = str(evidence.get("id") or "")
    original_text = str(evidence.get("quote") or "").strip()
    if not evidence_span_id or evidence_span_id != evidence_span_ids[0] or not original_text:
        return None
    return {
        "segment_id": segment_id,
        "evidence_span_id": evidence_span_id,
        "original_text": original_text,
        "corrected_text": corrected,
        "source": "combined_suggestion",
        "usage": dict(usage),
    }


def build_enabled_execution_runs(
    previews: list[dict[str, Any]],
    config: LlmConfig,
    client: LlmClient | None = None,
) -> list[dict[str, Any]]:
    """Execute LLM for each preview; return real runs with cards.

    A failure on one candidate does not abort the batch; the run is marked
    'failed' with llm_call_status='error'.
    """
    runs: list[dict[str, Any]] = []
    for preview in previews:
        try:
            run = execute_candidate(preview, config, client)
        except Exception as exc:
            _log.error(
                "llm.call.error",
                candidate_id=preview.get("target_candidate_id"),
                error_code=type(exc).__name__,
                exc_info=True,
            )
            safe_error = provider_error_payload(
                error_code="llm_provider_failed",
                message="LLM provider request failed",
            )
            run = {
                **preview,
                "run_id": f"asr_llm_execution_run_enabled_{preview.get('execution_id', '')}",
                "run_status": "failed",
                "execution_status": "error",
                "llm_call_status": "error",
                "card_status": "not_created",
                **safe_error,
            }
        runs.append(run)
    return runs
