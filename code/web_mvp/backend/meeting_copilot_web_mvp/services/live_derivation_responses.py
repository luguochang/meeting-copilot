from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp import metrics as _metrics

from ..schemas.sessions import CreateLlmExecutionRunsRequest
from .app_constants import DETERMINISTIC_DEMO_DERIVATION_MODE, _log
from .derivation_policy import _ensure_enabled_llm_allowed, _ensure_llm_provider_allowed_for_derivation
from .execution_previews import (
    _disabled_execution_runs_from_record,
    _enabled_execution_candidate_limit,
    _execution_previews_from_record,
    _select_enabled_execution_previews,
)
from .live_history import _merge_records_by_id, _persist_asr_live_record_fields
from .review_source import generation_record, publish_direct_result


class LiveDerivationResponsesMixin:
    def _asr_live_session_llm_execution_runs_response(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
        *,
        allow_non_acceptance_execution: bool,
        execution_boundary: str,
    ) -> dict[str, Any]:
        record = self._get_asr_live_record_for_derivation(session_id)
        candidate_selection: dict[str, Any] | None = None
        if payload.mode == "disabled":
            config = None
            llm_provider = llm_service.provider_metadata(config)
            runs = _disabled_execution_runs_from_record(record)
        elif payload.mode == DETERMINISTIC_DEMO_DERIVATION_MODE and allow_non_acceptance_execution:
            llm_provider = self._deterministic_demo_provider_metadata()
            quality_block = self._quality_blocked_demo_derivation(record)
            if quality_block:
                return {
                    "session_id": session_id,
                    "source": record["source"],
                    "trace_kind": record["trace_kind"],
                    "executor_mode": payload.mode,
                    "llm_provider": llm_provider,
                    "run_count": 0,
                    "runs": [],
                    **quality_block,
                }
            execution_boundary = "demo_no_cost_execution"
            runs, record = self._persist_demo_execution_cards(record)
        elif payload.mode == "enabled":
            config, llm_provider = self._live_execution_provider(record, allow_non_acceptance_execution)
            runs, candidate_selection = self._build_live_execution_candidates(payload, record, session_id, config)
            record = self._save_live_execution_cards(runs, record)
        else:
            raise HTTPException(
                status_code=422,
                detail=f"unsupported llm execution mode: {payload.mode}",
            )
        return {
            "session_id": session_id,
            "source": record["source"],
            "trace_kind": record["trace_kind"],
            "executor_mode": payload.mode,
            "execution_boundary": execution_boundary,
            "llm_provider": llm_provider,
            "run_count": len(runs),
            "runs": runs,
            **({"candidate_selection": candidate_selection} if candidate_selection else {}),
        }

    def _persist_demo_execution_cards(self, record):
        runs = self._deterministic_demo_execution_runs_from_record(record)
        cards = [
            dict(run["card"])
            for run in runs
            if run.get("run_status") == "completed" and isinstance(run.get("card"), dict)
        ]
        if cards:
            record = _persist_asr_live_record_fields(
                self.asr_live_repo,
                record,
                suggestion_cards=_merge_records_by_id(
                    list(record.get("suggestion_cards") or []),
                    cards,
                    key="card_id",
                ),
            )
        return runs, record

    def _live_execution_provider(self, record, allow_non_acceptance_execution):
        _ensure_enabled_llm_allowed(
            record,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "LLM execution enabled but LLM_GATEWAY_BASE_URL / LLM_GATEWAY_API_KEY not configured in environment"
                ),
            )
        config = llm_service.realtime_config(config)
        _ensure_llm_provider_allowed_for_derivation(
            config,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        llm_provider = llm_service.provider_metadata(config)
        return config, llm_provider

    def _build_live_execution_candidates(self, payload, record, session_id, config):
        max_candidates, selection_reason = _enabled_execution_candidate_limit(payload.max_candidates)
        previews, candidate_selection = _select_enabled_execution_previews(
            _execution_previews_from_record(record),
            max_candidates=max_candidates,
            requested_max_candidates=payload.max_candidates,
            selection_reason=selection_reason,
        )
        if candidate_selection["selection_applied"]:
            _log.info(
                "llm.execution.candidate_selection_applied",
                session_id=session_id,
                total_candidates=candidate_selection["total_candidates"],
                selected_count=candidate_selection["selected_count"],
                skipped_count=candidate_selection["skipped_count"],
                policy_version=candidate_selection["policy_version"],
            )
        runs = []
        for preview in previews:
            self._enforce_llm_budget(session_id, purpose="formal_suggestion", config=config)
            candidate_runs = llm_service.build_enabled_execution_runs([preview], config)
            runs.extend(candidate_runs)
            for run in candidate_runs:
                self._record_llm_usage(
                    session_id,
                    purpose="formal_suggestion",
                    config=config,
                    usage=run.get("llm_usage"),
                )
        _metrics.metrics.inc("llm_calls", len(runs))
        _metrics.metrics.inc("cards_created", sum(1 for r in runs if r.get("card_status") == "new"))
        return runs, candidate_selection

    def _save_live_execution_cards(self, runs, record):
        cards = [
            dict(run["card"])
            for run in runs
            if run.get("run_status") == "completed" and isinstance(run.get("card"), dict)
        ]
        if cards:
            record = _persist_asr_live_record_fields(
                self.asr_live_repo,
                record,
                suggestion_cards=_merge_records_by_id(
                    list(record.get("suggestion_cards") or []),
                    cards,
                    key="card_id",
                ),
            )
        return record

    def _asr_live_session_approach_cards_response(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
        *,
        allow_non_acceptance_execution: bool,
        execution_boundary: str,
        persist_result: bool = True,
        deadline_at_ms: int | None = None,
        review_source: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        record, source_hash = generation_record(self, session_id, payload.mode, persist_result, review_source)
        if payload.mode == "disabled":
            # Disabled mode: return existing approach cards from record without calling LLM
            existing_cards = list(record.get("approach_cards") or [])
            config = None
            llm_provider = llm_service.provider_metadata(config)
            return {
                "session_id": session_id,
                "source": record["source"],
                "trace_kind": record["trace_kind"],
                "execution_boundary": execution_boundary,
                "approach_mode": "disabled",
                "approach_cards": existing_cards,
                "count": len(existing_cards),
                "llm_provider": llm_provider,
                "llm_usage": self._zero_llm_usage(),
                "degraded": False,
            }
        if payload.mode == DETERMINISTIC_DEMO_DERIVATION_MODE and allow_non_acceptance_execution:
            return self._demo_live_approach_response(record, session_id)
        if payload.mode != "enabled":
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "unsupported_approach_mode",
                    "message": f"不支持的方案模式: {payload.mode}，请使用 'enabled'、'disabled' 或 'deterministic_demo'",
                },
            )
        return self._enabled_live_approach_response(
            record,
            allow_non_acceptance_execution,
            session_id,
            deadline_at_ms,
            persist_result,
            execution_boundary,
            source_hash,
        )

    def _demo_live_approach_response(self, record, session_id):
        quality_block = self._quality_blocked_demo_derivation(record)
        if quality_block:
            return {
                "session_id": session_id,
                "source": record["source"],
                "trace_kind": record["trace_kind"],
                "approach_cards": [],
                "count": 0,
                "llm_provider": self._deterministic_demo_provider_metadata(),
                "llm_usage": self._zero_llm_usage(),
                **quality_block,
            }
        cards = self._deterministic_demo_approach_cards(record)
        record = _persist_asr_live_record_fields(
            self.asr_live_repo,
            record,
            approach_cards=_merge_records_by_id(
                list(record.get("approach_cards") or []),
                cards,
                key="card_id",
            ),
        )
        return {
            "session_id": session_id,
            "source": record["source"],
            "trace_kind": record["trace_kind"],
            "execution_boundary": "demo_no_cost_execution",
            "approach_cards": cards,
            "count": len(cards),
            "llm_provider": self._deterministic_demo_provider_metadata(),
            "llm_usage": self._zero_llm_usage(),
            "degraded": False,
        }

    def _enabled_live_approach_response(
        self,
        record,
        allow_non_acceptance_execution,
        session_id,
        deadline_at_ms,
        persist_result,
        execution_boundary, source_hash,
    ):
        _ensure_enabled_llm_allowed(
            record,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    "LLM execution enabled but LLM_GATEWAY_BASE_URL / LLM_GATEWAY_API_KEY not configured in environment"
                ),
            )
        llm_provider = llm_service.provider_metadata(config)
        _ensure_llm_provider_allowed_for_derivation(
            config,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        transcript_text = self._transcript_text_from_record(record)
        self._enforce_llm_budget(session_id, purpose="approach_cards", config=config)
        cards, usage, degraded = llm_service.build_approach_cards(
            transcript_text,
            self._post_meeting_provider_config(config, deadline_at_ms),
            durable=not persist_result,
        )
        self._record_llm_usage(
            session_id,
            purpose="approach_cards",
            config=config,
            usage=usage,
        )
        if cards and persist_result:
            publish_direct_result(
                self, record, source_hash,
                approach_cards=_merge_records_by_id(
                    list(record.get("approach_cards") or []),
                    cards,
                    key="card_id",
                ),
            )
        return {
            "session_id": session_id,
            "source": record["source"],
            "trace_kind": record["trace_kind"],
            "execution_boundary": execution_boundary,
            "approach_cards": cards,
            "count": len(cards),
            "llm_provider": llm_provider,
            "llm_usage": usage,
            "degraded": degraded,
        }

    def _asr_live_session_minutes_response(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
        *,
        allow_non_acceptance_execution: bool,
        execution_boundary: str,
        persist_result: bool = True,
        deadline_at_ms: int | None = None,
        review_source: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        record, source_hash = generation_record(self, session_id, payload.mode, persist_result, review_source)
        if payload.mode == "disabled":
            # Disabled mode: return existing minutes from record without calling LLM
            existing_minutes = record.get("minutes") or {}
            minutes_md = str(existing_minutes.get("minutes_md") or "")
            config = None
            llm_provider = llm_service.provider_metadata(config)
            return {
                "session_id": session_id,
                "execution_boundary": execution_boundary,
                "minutes_mode": "disabled",
                "minutes_md": minutes_md,
                "llm_provider": llm_provider,
                "llm_usage": self._zero_llm_usage(),
                "degraded": False,
            }
        if payload.mode == DETERMINISTIC_DEMO_DERIVATION_MODE and allow_non_acceptance_execution:
            return self._demo_live_minutes_response(record, session_id)
        if payload.mode != "enabled":
            raise HTTPException(
                status_code=422,
                detail={
                    "error": "unsupported_minutes_mode",
                    "message": f"不支持的纪要模式: {payload.mode}，请使用 'enabled'、'disabled' 或 'deterministic_demo'",
                },
            )
        return self._enabled_live_minutes_response(
            record,
            allow_non_acceptance_execution,
            session_id,
            deadline_at_ms,
            persist_result,
            execution_boundary,
            source_hash,
        )

    def _demo_live_minutes_response(self, record, session_id):
        quality_block = self._quality_blocked_demo_derivation(record)
        if quality_block:
            return {
                "session_id": session_id,
                "minutes_md": "",
                "llm_provider": self._deterministic_demo_provider_metadata(),
                "llm_usage": self._zero_llm_usage(),
                **quality_block,
            }
        markdown = self._deterministic_demo_minutes(record)
        minutes_payload = {
            "minutes_md": markdown,
            "llm_usage": self._zero_llm_usage(),
            "degraded": False,
            "llm_provider": self._deterministic_demo_provider_metadata(),
        }
        record = _persist_asr_live_record_fields(
            self.asr_live_repo,
            record,
            minutes=minutes_payload,
        )
        return {
            "session_id": session_id,
            "execution_boundary": "demo_no_cost_execution",
            "minutes_md": markdown,
            "llm_provider": self._deterministic_demo_provider_metadata(),
            "llm_usage": self._zero_llm_usage(),
            "degraded": False,
        }

    def _enabled_live_minutes_response(
        self, record, allow_non_acceptance_execution, session_id, deadline_at_ms, persist_result,
        execution_boundary, source_hash,
    ):
        _ensure_enabled_llm_allowed(
            record,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise HTTPException(
                status_code=422,
                detail="LLM execution enabled but LLM_GATEWAY_BASE_URL / LLM_GATEWAY_API_KEY not configured in environment",
            )
        _ensure_llm_provider_allowed_for_derivation(
            config,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        self._enforce_llm_budget(session_id, purpose="minutes_markdown", config=config)
        markdown, structured, usage, degraded = llm_service.build_minutes_artifact(
            self._transcript_text_from_record(record),
            self._post_meeting_provider_config(config, deadline_at_ms),
            durable=not persist_result,
        )
        self._record_llm_usage(
            session_id,
            purpose="minutes_markdown",
            config=config,
            usage=usage,
        )
        minutes_payload = {
            "minutes_md": markdown,
            "minutes_json": structured,
            "llm_usage": usage,
            "degraded": degraded,
        }
        if persist_result and markdown.strip():
            publish_direct_result(self, record, source_hash, minutes=minutes_payload)
        return {
            "session_id": session_id,
            "execution_boundary": execution_boundary,
            "minutes_md": markdown,
            "minutes": structured,
            "llm_usage": usage,
            "degraded": degraded,
            **(
                {
                    "error_code": "llm_minutes_generation_failed",
                    "message": "模型没有返回可解析纪要，文字稿和录音已保留，请稍后重试。",
                }
                if degraded
                else {}
            ),
        }
