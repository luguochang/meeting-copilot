from __future__ import annotations

import math
import os
import time
from datetime import datetime
from typing import Any

from meeting_copilot_web_mvp import auto_suggestion_orchestrator, llm_service
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller

from ..schemas.settings import SettingsPayload
from .copilot_settings import coach_available, coach_requested, legacy_runtime
from .runtime_policy import _coach_enabled_by_environment


class UsageAccountingMixin:
    def _current_settings(self) -> dict[str, Any]:
        return SettingsPayload.model_validate(self.settings_usage_repo.get_settings()).model_dump(mode="json")

    def _realtime_coach_enabled(self) -> bool:
        # The original Pi lanes also project saved decisions and support
        # injected local providers. Their policy is independent of connectivity.
        if legacy_runtime():
            return _coach_enabled_by_environment() and coach_requested(self)
        return coach_available() and coach_requested(self)

    def _current_auto_suggestion_runtime_policy(self) -> dict[str, Any]:
        return auto_suggestion_orchestrator.build_runtime_policy(
            self._current_settings()["suggestions"],
            degradation_level=get_degradation_controller().level,
        )

    def _persist_auto_suggestion_runtime_policy(
        self,
        session_id: str,
        runtime_policy: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:

        def persist_runtime_policy(latest: dict[str, Any]) -> dict[str, Any]:
            updated, _status = auto_suggestion_orchestrator.apply_runtime_policy(
                latest,
                runtime_policy,
            )
            return updated

        updated = self.asr_live_repo.update(session_id, persist_runtime_policy)
        return (
            updated,
            auto_suggestion_orchestrator.status_from_record(updated),
        )

    def _llm_cost_rates(self) -> tuple[float, float] | None:
        prompt_raw = os.environ.get("LLM_PROMPT_CNY_PER_1M_TOKENS")
        completion_raw = os.environ.get("LLM_COMPLETION_CNY_PER_1M_TOKENS")
        if prompt_raw is None or completion_raw is None:
            return None
        try:
            prompt_rate = float(prompt_raw)
            completion_rate = float(completion_raw)
        except ValueError:
            return None
        if (
            not math.isfinite(prompt_rate)
            or not math.isfinite(completion_rate)
            or prompt_rate < 0
            or completion_rate < 0
        ):
            return None
        return prompt_rate, completion_rate

    def _estimated_usage_cost(self, record: dict[str, Any], rates: tuple[float, float]) -> float:
        prompt_rate, completion_rate = rates
        return (
            int(record.get("prompt_tokens") or 0) * prompt_rate
            + int(record.get("completion_tokens") or 0) * completion_rate
        ) / 1_000_000

    def _period_start_ms(self, *, month: bool) -> int:
        now = datetime.now().astimezone()
        start = now.replace(
            day=1 if month else now.day,
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        )
        return int(start.timestamp() * 1_000)

    def _usage_cost_total(self, records: list[dict[str, Any]], rates: tuple[float, float]) -> float:
        return sum(self._estimated_usage_cost(record, rates) for record in records)

    def _usage_has_pricing_split(self, record: dict[str, Any]) -> bool:
        return int(record.get("total_tokens") or 0) == (
            int(record.get("prompt_tokens") or 0) + int(record.get("completion_tokens") or 0)
        )

    def _estimated_period_cost(
        self,
        records: list[dict[str, Any]],
        rates: tuple[float, float] | None,
    ) -> float | None:
        if rates is None or any(not self._usage_has_pricing_split(record) for record in records):
            return None
        return self._usage_cost_total(records, rates)

    def _record_llm_usage(
        self,
        session_id: str,
        *,
        purpose: str,
        config: llm_service.LlmConfig,
        usage: dict[str, Any] | None,
    ) -> None:
        if config.is_mock:
            return
        usage = dict(usage or {})
        prompt_tokens = max(0, int(usage.get("prompt_tokens") or 0))
        completion_tokens = max(0, int(usage.get("completion_tokens") or 0))
        total_tokens = max(
            prompt_tokens + completion_tokens,
            int(usage.get("total_tokens") or 0),
        )
        if total_tokens <= 0:
            return
        audit = llm_service.provider_audit_metadata(config, purpose=purpose)
        self.settings_usage_repo.record_usage(
            session_id=session_id,
            purpose=purpose,
            provider=audit["provider"],
            model=audit["model"],
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            timestamp_ms=int(time.time() * 1_000),
        )

    def _llm_session_evidence(self, session_id: str) -> dict[str, Any]:
        """Return safe, session-scoped evidence that paid LLM work really ran."""
        config = llm_service.LlmConfig.from_env()
        usage_records = [
            record
            for record in self.settings_usage_repo.list_usage(session_id=session_id)
            if int(record.get("total_tokens") or 0) > 0
        ]
        provider = (
            llm_service.provider_identifier(config)
            if config is not None
            else (str(usage_records[0].get("provider") or "not_configured") if usage_records else "not_configured")
        )
        model = (
            str(config.model)
            if config is not None
            else (str(usage_records[0].get("model") or "not_called") if usage_records else "not_called")
        )
        is_mock = bool(config.is_mock) if config is not None else False
        called = bool(usage_records)
        return {
            "schema_version": "llm-session-evidence.v1",
            "source": "runtime_config_and_usage_ledger",
            "configured": config is not None,
            "provider": provider,
            "model": model,
            "is_mock": is_mock,
            "gateway_base_url_kind": llm_service.gateway_base_url_kind(config.base_url if config is not None else None),
            "llm_called": called,
            "llm_call_count": len(usage_records),
            "llm_usage_total_tokens": sum(int(record.get("total_tokens") or 0) for record in usage_records),
        }

    def _meeting_llm_usage_summary(self, session_id: str) -> dict[str, Any]:
        records = self.settings_usage_repo.list_usage(session_id=session_id)
        rates = self._llm_cost_rates()
        estimated_cost = self._estimated_period_cost(records, rates)
        purposes: dict[str, dict[str, int]] = {}
        for record in records:
            purpose = str(record.get("purpose") or "unknown")
            summary = purposes.setdefault(
                purpose,
                {
                    "call_count": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            )
            summary["call_count"] += 1
            summary["prompt_tokens"] += int(record.get("prompt_tokens") or 0)
            summary["completion_tokens"] += int(record.get("completion_tokens") or 0)
            summary["total_tokens"] += int(record.get("total_tokens") or 0)
        return {
            "call_count": len(records),
            "prompt_tokens": sum(int(record.get("prompt_tokens") or 0) for record in records),
            "completion_tokens": sum(int(record.get("completion_tokens") or 0) for record in records),
            "total_tokens": sum(int(record.get("total_tokens") or 0) for record in records),
            "estimated_cost_cny": estimated_cost,
            "cost_status": "estimated" if estimated_cost is not None else "unavailable",
            "purposes": purposes,
        }
