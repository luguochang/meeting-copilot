from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import correction_budget_policy, llm_service
from meeting_copilot_web_mvp.degradation_controller import get_degradation_controller

from .app_constants import _log


class ProviderBudgetMixin:
    def _cost_stats(self) -> dict[str, Any]:
        all_records = self.settings_usage_repo.list_usage()
        latest_session_id = str(all_records[-1]["session_id"]) if all_records else None
        session_records = (
            [record for record in all_records if record["session_id"] == latest_session_id]
            if latest_session_id is not None
            else []
        )
        today_records = [
            record for record in all_records if int(record["timestamp_ms"]) >= self._period_start_ms(month=False)
        ]
        month_records = [
            record for record in all_records if int(record["timestamp_ms"]) >= self._period_start_ms(month=True)
        ]
        rates = self._llm_cost_rates()
        breakdown = self._monthly_usage_breakdown(month_records, rates)
        session_cost = self._estimated_period_cost(session_records, rates)
        today_cost = self._estimated_period_cost(today_records, rates)
        month_cost = self._estimated_period_cost(month_records, rates)
        cost_status = "estimated" if month_cost is not None else "unavailable"
        return {
            "currentSession": session_cost,
            "today": today_cost,
            "month": month_cost,
            "currentSessionTokens": sum(int(record.get("total_tokens") or 0) for record in session_records),
            "todayTokens": sum(int(record.get("total_tokens") or 0) for record in today_records),
            "monthTokens": sum(int(record.get("total_tokens") or 0) for record in month_records),
            "breakdown": breakdown,
            "currency": "CNY",
            "costStatus": cost_status,
            "estimated": cost_status == "estimated",
            "currentSessionId": latest_session_id,
            "rateEnvironmentVariables": {
                "prompt": "LLM_PROMPT_CNY_PER_1M_TOKENS",
                "completion": "LLM_COMPLETION_CNY_PER_1M_TOKENS",
            },
        }

    def _monthly_usage_breakdown(self, month_records, rates):
        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for record in month_records:
            key = (record["purpose"], record["provider"], record["model"])
            group = groups.setdefault(
                key,
                {
                    "name": record["purpose"],
                    "purpose": record["purpose"],
                    "provider": record["provider"],
                    "model": record["model"],
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            )
            group["prompt_tokens"] += int(record["prompt_tokens"])
            group["completion_tokens"] += int(record["completion_tokens"])
            group["total_tokens"] += int(record["total_tokens"])
        breakdown: list[dict[str, Any]] = []
        for group in groups.values():
            group["tokens"] = group["total_tokens"]
            group_cost = self._estimated_period_cost([group], rates)
            group["estimated_cost_cny"] = group_cost
            group["costStatus"] = "estimated" if group_cost is not None else "unavailable"
            breakdown.append(group)
        breakdown.sort(key=lambda item: (item["purpose"], item["provider"], item["model"]))
        return breakdown

    def _enforce_llm_budget(
        self,
        session_id: str,
        *,
        purpose: str,
        config: llm_service.LlmConfig | None,
    ) -> None:
        self._require_llm_budget_admission(session_id, purpose)
        if config is None:
            return
        if config.is_mock:
            return
        # A test/acceptance gateway may be explicitly declared unmetered. The
        # correction lane still remains bounded by its own timeout and strict
        # revision validator, but it does not need synthetic cost rates.
        if (
            purpose == "realtime_transcript_correction"
            and str(os.environ.get("LLM_CORRECTION_PRICING_MODE") or "").strip().lower()
            == correction_budget_policy.PRICING_MODE_UNMETERED
        ):
            return
        rates = self._llm_cost_rates()
        if rates is None:
            _log.warning(
                "llm.budget.unavailable",
                session_id=session_id,
                purpose=purpose,
                reason="rates_not_configured",
            )
            return
        self._check_llm_spending_limits(session_id, purpose, rates)

    def _require_llm_budget_admission(self, session_id, purpose):
        degradation = get_degradation_controller()
        if not degradation.can_call_llm():
            reason = f"degradation_level_{degradation.level}_paid_ai_disabled"
            try:
                self.asr_live_repo.update(
                    session_id,
                    lambda record: {
                        **record,
                        "degradation_reasons": list(
                            dict.fromkeys(
                                [
                                    *list(record.get("degradation_reasons") or []),
                                    reason,
                                ]
                            )
                        ),
                    },
                )
            except (KeyError, ValueError):
                pass
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "llm_disabled_by_degradation",
                    "purpose": purpose,
                    "degradationLevel": degradation.level,
                    "reason": degradation.reason,
                },
            )

    def _check_llm_spending_limits(self, session_id, purpose, rates):
        settings = self._current_settings()
        budget = settings["budget"]
        session_records = self.settings_usage_repo.list_usage(session_id=session_id)
        daily_records = self.settings_usage_repo.list_usage(since_ms=self._period_start_ms(month=False))
        if any(not self._usage_has_pricing_split(record) for record in [*session_records, *daily_records]):
            _log.warning(
                "llm.budget.unavailable",
                session_id=session_id,
                purpose=purpose,
                reason="usage_token_split_unavailable",
            )
            return
        session_cost = self._usage_cost_total(session_records, rates)
        daily_cost = self._usage_cost_total(daily_records, rates)
        checks = (
            ("session", session_cost, float(budget["session_limit_cny"])),
            ("daily", daily_cost, float(budget["daily_limit_cny"])),
        )
        for scope, current_cost, limit in checks:
            if current_cost >= limit:
                raise HTTPException(
                    status_code=429,
                    detail={
                        "error": "llm_budget_exceeded",
                        "scope": scope,
                        "purpose": purpose,
                        "currentEstimatedCostCny": current_cost,
                        "limitCny": limit,
                        "costStatus": "estimated",
                    },
                )
