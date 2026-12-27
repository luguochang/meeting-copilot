from __future__ import annotations

from typing import Any

from .app_constants import DETERMINISTIC_DEMO_MODEL, DETERMINISTIC_DEMO_PROMPT_VERSION, DETERMINISTIC_DEMO_PROVIDER
from .execution_previews import _execution_previews_from_record


class DemoLiveDerivationsMixin:
    def _deterministic_demo_minutes(self, record: dict[str, Any]) -> str:
        text = self._deterministic_demo_transcript_text(record)
        quote = self._first_transcript_quote(record)
        has_product = self._deterministic_demo_is_product_feedback_context(text)
        has_release = self._deterministic_demo_is_release_context(text)
        if has_release and not has_product:
            return self._demo_release_minutes(quote)

        key_points, actions, risks, questions = self._demo_minutes_outline(text)

        return "\n".join(
            [
                "# 会议纪要",
                "",
                "## 讨论主题",
                f"- {self._sentence_bullet(text, '本次会议', 48)}。",
                "",
                "## 已确认重点",
                *[f"- {point}" for point in key_points],
                "",
                "## 行动项",
                *[f"- {action}" for action in actions],
                "",
                "## 风险",
                *[f"- {risk}" for risk in risks[:3]],
                "",
                "## 未闭环问题",
                *[f"- {question}" for question in questions[:3]],
                "",
                "## 证据片段",
                f"- {quote}",
            ]
        )

    def _demo_release_minutes(self, quote):
        return "\n".join(
            [
                "# 会议纪要",
                "",
                "## 已确认决策",
                "- 先按小流量灰度推进，并以错误率阈值作为回滚条件。",
                "",
                "## 行动项",
                "- 明确回滚负责人、观察窗口和兼容性测试补充项。",
                "",
                "## 风险",
                "- 如果负责人和阈值没有写入发布检查表，异常时容易延迟决策。",
                "",
                "## 未闭环问题",
                "- 错误率阈值、P99 观察窗口和值班 owner 需要在发布前确认。",
                "",
                "## 证据片段",
                f"- {quote}",
            ]
        )

    def _demo_minutes_outline(self, text):
        key_points = self._deterministic_demo_key_points(text)
        actions = self._deterministic_demo_action_items(text)
        risks: list[str] = []
        if "最后一句话" in text or "持续看到" in text:
            risks.append("如果页面只显示最后一句话，会议中用户会丢失前文上下文。")
        if "导出" in text or "录音" in text:
            risks.append("录音、文字稿和会议纪要入口如果不清晰，会影响会后复盘效率。")
        if not risks:
            risks.append("需要把讨论内容转成可验收项，否则会后容易遗漏。")
        questions: list[str] = []
        if "首页" in text or "下一步" in text:
            questions.append("首页下一步引导的验收标准是什么？")
        if "持续看到" in text or "最后一句话" in text:
            questions.append("实时文字展示需要保留多少上下文、如何处理 ASR 修正？")
        if not questions:
            questions.append("下一步优先级、负责人和截止时间需要确认。")
        return key_points, actions, risks, questions

    def _deterministic_demo_execution_runs_from_record(self, record: dict[str, Any]) -> list[dict[str, Any]]:
        session_id = str(record.get("session_id", ""))
        previews = _execution_previews_from_record(record)
        if not previews:
            previews = self._fallback_demo_execution_previews(session_id, record)
        runs: list[dict[str, Any]] = []
        suggestion_text = self._deterministic_demo_suggestion_text(record)
        for index, preview in enumerate(previews[:3]):
            request_id = str(preview.get("request_id") or f"request_{index}")
            card = {
                "card_id": f"deterministic_demo_suggestion_card_{request_id}",
                "card_status": "new",
                "schema_name": "SuggestionCardV1",
                "gap_rule_id": preview.get("gap_rule_id"),
                "target_type": preview.get("target_type") or "Risk",
                "target_id": preview.get("target_id"),
                "suggestion_text": suggestion_text,
                "confidence": 0.86,
                "trigger_reason": preview.get("suggested_prompt") or preview.get("input_summary") or suggestion_text,
                "evidence_span_ids": list(preview.get("evidence_span_ids") or []),
                "evidence_spans": list(preview.get("evidence_spans") or []),
                "evidence_context": str(preview.get("evidence_context") or self._first_transcript_quote(record)),
                "source_event_ids": list(preview.get("source_event_ids") or []),
                "llm_trace": {
                    "provider": DETERMINISTIC_DEMO_PROVIDER,
                    "model": DETERMINISTIC_DEMO_MODEL,
                    "prompt_version": DETERMINISTIC_DEMO_PROMPT_VERSION,
                    "call_count": 0,
                    "retry_count": 0,
                    "usage": self._zero_llm_usage(),
                },
            }
            runs.append(
                {
                    **preview,
                    "run_id": f"asr_llm_execution_run_deterministic_demo_{request_id}",
                    "run_status": "completed",
                    "execution_status": "executed_demo_no_cost",
                    "provider": DETERMINISTIC_DEMO_PROVIDER,
                    "model": DETERMINISTIC_DEMO_MODEL,
                    "prompt_version": DETERMINISTIC_DEMO_PROMPT_VERSION,
                    "llm_call_status": "not_called",
                    "schema_status": "generated",
                    "card_status": "new",
                    "cost_status": "no_cost",
                    "idempotency_key": f"live_asr_execution_run:deterministic_demo:{session_id}:{request_id}",
                    "card": card,
                    "llm_usage": self._zero_llm_usage(),
                }
            )
        return runs

    def _fallback_demo_execution_previews(self, session_id, record):
        previews = [
            {
                "execution_id": f"deterministic_demo_preview_{session_id}",
                "execution_status": "preview_only",
                "request_id": "deterministic_demo_request",
                "request_draft_event_id": "",
                "request_draft_sequence": 0,
                "request_type": "suggestion_card",
                "target_candidate_id": "deterministic_demo_candidate",
                "target_type": "Risk",
                "target_id": "deterministic_demo_target",
                "gap_rule_id": "deterministic_demo_packaged_probe",
                "prompt_version": "suggestion-card-execution-preview.v1",
                "provider": "not_configured",
                "model": "not_called",
                "llm_call_status": "not_called",
                "schema_name": "SuggestionCardV1",
                "schema_status": "not_generated",
                "card_status": "not_created",
                "cost_status": "not_estimated",
                "idempotency_key": f"live_asr_execution_preview:{session_id}:deterministic_demo_request",
                "source_event_ids": [],
                "evidence_span_ids": [],
                "evidence_spans": [],
                "evidence_context": self._first_transcript_quote(record),
                "segment_batch": [],
                "candidate_confidence": 0.86,
                "candidate_confidence_level": "medium",
                "candidate_degradation_reasons": [],
                "input_summary": self._first_transcript_quote(record),
                "suggested_prompt": self._deterministic_demo_suggestion_text(record),
            }
        ]
        return previews
