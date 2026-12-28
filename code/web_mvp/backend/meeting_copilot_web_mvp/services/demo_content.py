from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import realtime_transcript_correction

from .app_constants import (
    ASR_SEMANTIC_QUALITY_FORMAL_INPUT_SOURCES,
    DETERMINISTIC_DEMO_MODEL,
    DETERMINISTIC_DEMO_PROMPT_VERSION,
    DETERMINISTIC_DEMO_PROVIDER,
)
from .derivation_policy import _recompute_asr_semantic_quality
from .live_history import (
    _asr_live_event_source_metadata,
    _asr_live_input_source,
    _formal_derivation_quality_blocked,
)


class DemoContentMixin:
    def _get_asr_live_record_for_derivation(self, session_id: str, *, persist_quality: bool = True) -> dict[str, Any]:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return (
            self._migrate_asr_live_quality_record(record)
            if persist_quality
            else _recompute_asr_semantic_quality(record)
        )

    def _migrate_asr_live_quality_record(self, record: dict[str, Any]) -> dict[str, Any]:
        """Persist the current quality policy so old sessions cannot stay gated.

        Quality policy changes are intentionally data migrations: the same
        canonical transcript must drive the history list, gates, and derived
        results. A stale semantic-only degradation is removed when the new
        policy classifies the transcript as readable.
        """
        provider = str(record.get("provider") or "")
        is_mock = bool(record.get("is_mock")) or provider in {"local_mock_asr", "fake"}
        ingest_mode = str(record.get("ingest_mode") or "")
        input_source = _asr_live_input_source(
            record,
            provider=provider,
            is_mock=is_mock,
            ingest_mode=ingest_mode,
        )
        if input_source not in ASR_SEMANTIC_QUALITY_FORMAL_INPUT_SOURCES:
            return record
        normalized = _recompute_asr_semantic_quality(record)
        if normalized.get("asr_semantic_quality") == record.get("asr_semantic_quality") and normalized.get(
            "degradation_reasons"
        ) == record.get("degradation_reasons"):
            return record
        session_id = str(record.get("session_id") or "")
        if not session_id:
            return normalized
        try:
            return self.asr_live_repo.update(
                session_id,
                lambda latest: _recompute_asr_semantic_quality(latest),
            )
        except (KeyError, ValueError):
            return normalized

    def _deterministic_demo_provider_metadata(self) -> dict[str, Any]:
        return {
            "provider": DETERMINISTIC_DEMO_PROVIDER,
            "model": DETERMINISTIC_DEMO_MODEL,
            "is_mock": True,
            "configured_from_env": False,
        }

    def _zero_llm_usage(self) -> dict[str, int]:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

    def _first_transcript_quote(self, record: dict[str, Any]) -> str:
        for event in realtime_transcript_correction.effective_final_events(record):
            payload = event.get("payload") or {}
            text = str(payload.get("normalized_text") or payload.get("text") or event.get("text") or "").strip()
            if text:
                return text[:80]
        return "会议原话"

    def _deterministic_demo_transcript_text(self, record: dict[str, Any]) -> str:
        text = " ".join(
            str((event.get("payload") or {}).get("normalized_text") or (event.get("payload") or {}).get("text") or "")
            for event in realtime_transcript_correction.effective_final_events(record)
        )
        return re.sub(r"\s+", " ", text).strip()

    def _deterministic_demo_is_release_context(self, text: str) -> bool:
        return any(marker in text for marker in ("灰度", "回滚", "P99", "错误率", "发布评审", "发布门禁"))

    def _deterministic_demo_is_product_feedback_context(self, text: str) -> bool:
        return any(
            marker in text
            for marker in ("用户访谈反馈", "首页", "持续看到", "最后一句话", "录音", "文字稿", "会议纪要")
        )

    def _sentence_bullet(self, text: str, fallback: str, limit: int = 80) -> str:
        cleaned = re.sub(r"\s+", "", text).strip("，。；、 ")
        if not cleaned:
            cleaned = fallback
        if len(cleaned) > limit:
            cleaned = cleaned[:limit].rstrip("，。；、 ") + "..."
        return cleaned

    def _deterministic_demo_key_points(self, text: str) -> list[str]:
        points: list[str] = []
        if "用户访谈反馈" in text:
            points.append("本次讨论围绕用户访谈反馈。")
        if "首页" in text or "下一步" in text:
            points.append("首页需要更清楚地告诉新用户下一步该做什么。")
        if "持续看到" in text or "最后一句话" in text or "前面的讨论内容" in text:
            points.append("会议中需要持续看到前面的讨论内容，而不是只显示最后一句话。")
        if "录音" in text and ("文字稿" in text or "会议纪要" in text):
            points.append("结束后需要马上看到录音、文字稿和会议纪要。")
        if self._deterministic_demo_is_release_context(text):
            points.extend(
                [
                    "先按小流量灰度推进，并以错误率阈值作为回滚条件。",
                    "明确回滚负责人、观察窗口和兼容性测试补充项。",
                ]
            )
        if points:
            return points[:6]
        return [f"本次讨论重点：{self._sentence_bullet(text, '会议内容', 90)}。"]

    def _deterministic_demo_action_items(self, text: str) -> list[str]:
        actions: list[str] = []
        pattern = re.compile(
            r"([\u4e00-\u9fff]{2})(今天|明天|后天|本周|下周|周[一二三四五六日天])?"
            r"(负责|确认|补充)(.{1,24}?)(?=[，。；、\s]|[\u4e00-\u9fff]{2}(?:今天|明天|后天|本周|下周|周[一二三四五六日天])?(?:负责|确认|补充)|$)"
        )
        for match in pattern.finditer(text):
            owner, due, verb, item = match.groups()
            item = self._sentence_bullet(item, "相关事项", 24)
            action = f"{owner}{due or ''}{verb}{item}。"
            if action not in actions:
                actions.append(action)
            if len(actions) >= 4:
                break
        if actions:
            return actions
        if any(marker in text for marker in ("负责", "确认", "补充")):
            return ["把已提到的负责人、截止时间和验收口径整理成行动清单。"]
        return ["补充本次讨论的负责人、截止时间和验收口径。"]

    def _deterministic_demo_suggestion_text(self, record: dict[str, Any]) -> str:
        text = self._deterministic_demo_transcript_text(record)
        has_product = self._deterministic_demo_is_product_feedback_context(text)
        has_release = self._deterministic_demo_is_release_context(text)
        if has_product and has_release:
            return "建议把用户访谈反馈和发布评审拆成两组待办：一组验证首页引导、实时上下文和导出复盘，一组确认灰度阈值、回滚 owner 和监控口径。"
        if has_release:
            return "建议确认回滚负责人、错误率阈值和观察窗口，避免灰度异常时无人决策。"
        if has_product:
            return "建议把用户访谈反馈中的首页引导、实时上下文和导出复盘诉求拆成可验收清单。"
        return "建议把本次讨论中的结论、负责人、截止时间和未闭环问题整理成可执行清单。"

    def _deterministic_demo_approach_text(self, record: dict[str, Any]) -> tuple[str, str]:
        text = self._deterministic_demo_transcript_text(record)
        has_product = self._deterministic_demo_is_product_feedback_context(text)
        has_release = self._deterministic_demo_is_release_context(text)
        if has_product and has_release:
            return (
                "可以把用户访谈反馈先收敛为首页引导、实时上下文展示、录音、文字稿和会议纪要三类体验问题，同时把灰度比例、P99、错误率、回滚 owner 和 SLO 看板写成发布门禁。",
                "混合会议需要同时保留产品体验和发布风险两条主线",
            )
        if has_release:
            return (
                "可以把灰度推进、回滚阈值、负责人和值班窗口写成发布检查表。",
                "灰度发布方案需要可执行边界",
            )
        if has_product:
            return (
                "可以把用户访谈反馈先收敛为首页引导、实时上下文展示、录音、文字稿和会议纪要三类体验问题，再排优先级。",
                "用户反馈需要转成可验收的产品改进项",
            )
        return (
            "可以先把讨论内容分成已确认结论、待办事项和未闭环问题，再决定下一步优先级。",
            "普通会议需要沉淀为可执行复盘",
        )

    def _deterministic_demo_approach_cards(self, record: dict[str, Any]) -> list[dict[str, Any]]:
        quote = self._first_transcript_quote(record)
        suggestion_text, trigger_reason = self._deterministic_demo_approach_text(record)
        return [
            {
                "card_id": "deterministic_demo_approach_context_summary",
                "card_type": "approach.consideration",
                "card_status": "new",
                "suggestion_text": suggestion_text,
                "confidence": 0.88,
                "trigger_reason": trigger_reason,
                "evidence_quote": quote,
                "llm_trace": {
                    "provider": DETERMINISTIC_DEMO_PROVIDER,
                    "model": DETERMINISTIC_DEMO_MODEL,
                    "prompt_version": DETERMINISTIC_DEMO_PROMPT_VERSION,
                    "call_count": 0,
                    "usage": self._zero_llm_usage(),
                },
            }
        ]

    def _quality_blocked_demo_derivation(self, record: dict[str, Any]) -> dict[str, Any] | None:
        metadata = _asr_live_event_source_metadata(record)
        blockers = list(metadata.get("acceptance_blockers") or [])
        if not _formal_derivation_quality_blocked(metadata):
            return None
        return {
            "derivation_blocked": True,
            "execution_boundary": "demo_no_cost_quality_blocked",
            "degraded": True,
            "degradation_reasons": list(metadata.get("degradation_reasons") or []),
            "acceptance_blockers": blockers,
            "asr_semantic_quality": dict(metadata.get("asr_semantic_quality") or {}),
            "message": "识别语义质量不足：声音可用，但没有听清关键业务内容，先不生成正式建议。",
        }
