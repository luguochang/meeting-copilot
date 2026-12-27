from __future__ import annotations

import time
from typing import Any

from meeting_copilot_web_mvp import auto_suggestion_orchestrator, llm_service
from meeting_copilot_web_mvp.pipeline_trace import observe_provider_timing
from meeting_copilot_web_mvp.streaming_llm_provider import OpenAICompatibleStreamingProvider
from meeting_copilot_web_mvp.v2_streaming_suggestions import (
    build_realtime_suggestion_messages,
    generate_streaming_suggestion,
)

from .correction_audit import ProviderRuntimeNotConfiguredDeferred
from .derivation_policy import _ensure_llm_provider_allowed_for_derivation
from .execution_previews import _execution_previews_from_record
from .live_history import _enabled_llm_execution_blockers


class DurableSuggestionJobsMixin:
    async def _default_v2_suggestion_job_handler(
        self,
        job: dict[str, Any],
    ) -> dict[str, Any]:
        if self.v2_persistence is None:
            raise RuntimeError("V2 persistence is unavailable")
        if self._profile_disables_automatic_job(job):
            return self._profile_disabled_job_result()
        if self.v2_persistence.semantic_projection_mode == "llm_first":
            return {
                "generated_card_count": 0,
                "reason": "llm_first_intelligence_lane",
            }
        dependency_status = await self._wait_for_blocked_quality_correction(job)
        if dependency_status != "ready":
            return {
                "generated_card_count": 0,
                "reason": dependency_status,
            }
        if llm_service.LlmConfig.from_env() is None:
            raise ProviderRuntimeNotConfiguredDeferred()
        session_id = str(job["meeting_id"])
        lane_lease = self.llm_lane_locks.try_acquire(session_id, "suggestion")
        if lane_lease is None:
            raise RuntimeError("suggestion lane is already in flight")
        claim_id = f"durable_claim_{job['id']}"
        claimed: dict[str, Any] = {}
        try:
            return await self._execute_claimed_suggestion_job(session_id, job, claim_id, claimed)
        finally:
            lane_lease.release()

    def _select_durable_suggestion_previews(self, session_id, job, record):
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise ProviderRuntimeNotConfiguredDeferred()
        config = llm_service.realtime_config(config)
        _ensure_llm_provider_allowed_for_derivation(
            config,
            allow_non_acceptance_execution=False,
        )
        self._enforce_llm_budget(session_id, purpose="auto_suggestion", config=config)
        evidence_segment_id = str(job["evidence_segment_id"])
        previews = [
            preview
            for preview in _execution_previews_from_record(record)
            if evidence_segment_id in self._preview_segment_ids(preview)
        ]
        return config, evidence_segment_id, previews

    def _claim_durable_suggestion(self, previews, config, claim_id, claimed, session_id):
        def claim_latest(latest: dict[str, Any]) -> dict[str, Any]:
            claimed_record, _claimed_status, claim = auto_suggestion_orchestrator.claim_candidate(
                latest,
                previews=previews,
                config=config,
                acceptance_blockers=_enabled_llm_execution_blockers(latest),
                claim_id=claim_id,
                now_ms=time.time_ns() // 1_000_000,
            )
            if claim is not None:
                claimed.update(claim)
            return claimed_record

        record = self.asr_live_repo.update(session_id, claim_latest)
        return record

    def _durable_suggestion_provider(self, claimed, config):
        preview = dict(claimed["preview"])
        evidence_context = str(preview.get("evidence_context") or preview.get("input_summary") or "").strip()
        messages = build_realtime_suggestion_messages(
            gap=preview.get("suggested_prompt") or preview.get("input_summary"),
            evidence=evidence_context,
        )
        streaming_client = self._provider_client_for_lane("realtime")
        if streaming_client is None:
            raise RuntimeError("streaming LLM client is not started")
        provider = OpenAICompatibleStreamingProvider(
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
            client=streaming_client,
            timeout_seconds=min(config.timeout_seconds, 25.0),
            api_style=config.api_style,
        )
        return preview, evidence_context, messages, provider

    async def _stream_claimed_suggestion(self, job, messages, provider, claimed, claim_id, session_id):
        try:
            result = await generate_streaming_suggestion(
                job=job,
                messages=messages,
                provider=provider,
                persistence=self.v2_persistence,
            )
        except BaseException as exc:
            error_class = type(exc).__name__

            def release_failed_claim(latest: dict[str, Any]) -> dict[str, Any]:
                status = auto_suggestion_orchestrator.status_from_record(latest)
                reservations = dict(status.get("candidate_reservations") or {})
                candidate_id = str(claimed.get("candidate_id") or "")
                reservation = dict(reservations.get(candidate_id) or {})
                if str(reservation.get("claim_id") or "") == claim_id:
                    reservation.update(
                        {
                            "status": "retry_pending",
                            "completed_at_ms": time.time_ns() // 1_000_000,
                            "error_class": error_class,
                        }
                    )
                    reservations[candidate_id] = reservation
                    status["candidate_reservations"] = reservations
                    status["status"] = "provider_error"
                return {
                    **latest,
                    "auto_suggestion": auto_suggestion_orchestrator.persistable_status(status),
                }

            self.asr_live_repo.update(session_id, release_failed_claim)
            raise
        return result

    def _build_durable_suggestion_card(self, result, claimed, preview, evidence_context, config):
        suggestion = dict(result["suggestion"])
        suggestion_text = str(suggestion["text"])
        candidate_id = str(claimed["candidate_id"])
        card = {
            "card_id": suggestion["suggestion_id"],
            "card_status": "new",
            "schema_name": "SuggestionCardV1",
            "gap_rule_id": preview.get("gap_rule_id"),
            "target_type": preview.get("target_type"),
            "target_id": preview.get("target_id"),
            "suggestion_text": suggestion_text,
            "confidence": float(preview.get("candidate_confidence") or 0.8),
            "trigger_reason": str(preview.get("suggested_prompt") or ""),
            "evidence_span_ids": list(preview.get("evidence_span_ids") or []),
            "evidence_spans": list(preview.get("evidence_spans") or []),
            "evidence_context": evidence_context,
            "source_event_ids": list(preview.get("source_event_ids") or []),
            "llm_trace": {
                "provider": llm_service.provider_identifier(config),
                "model": config.model,
                "transport_mode": result["transport_mode"],
                "ttft_ms": result["ttft_ms"],
                "usage": dict(result.get("usage") or {}),
            },
        }
        return suggestion, candidate_id, card

    def _commit_durable_suggestion_card(self, candidate_id, claim_id, suggestion, card, session_id):
        def commit_legacy_projection(latest: dict[str, Any]) -> dict[str, Any]:
            status = auto_suggestion_orchestrator.status_from_record(latest)
            reservations = dict(status.get("candidate_reservations") or {})
            reservation = dict(reservations.get(candidate_id) or {})
            if str(reservation.get("claim_id") or "") != claim_id:
                raise RuntimeError("suggestion reservation changed before projection commit")
            now_ms = time.time_ns() // 1_000_000
            reservation.update({"status": "completed", "completed_at_ms": now_ms})
            reservations[candidate_id] = reservation
            status["candidate_reservations"] = reservations
            status["processed_candidate_ids"] = auto_suggestion_orchestrator.order_preserving_union(
                list(status.get("processed_candidate_ids") or []),
                [candidate_id],
            )
            status["call_timestamps_ms"] = [
                *list(status.get("call_timestamps_ms") or []),
                now_ms,
            ]
            status["status"] = "running"
            status["last_triggered_at_ms"] = now_ms
            status["last_successful_card_at_ms"] = now_ms
            cards = list(latest.get("suggestion_cards") or [])
            if suggestion["suggestion_id"] not in {str(existing.get("card_id") or "") for existing in cards}:
                cards.append(card)
            return {
                **latest,
                "suggestion_cards": cards,
                "auto_suggestion": auto_suggestion_orchestrator.persistable_status(status),
            }

        self.asr_live_repo.update(session_id, commit_legacy_projection)

    def _publish_durable_suggestion(
        self,
        job,
        session_id,
        result,
        claimed,
        preview,
        evidence_context,
        config,
        claim_id,
    ):
        observe_provider_timing(
            self.pipeline_traces,
            trace_id=str(job["id"]),
            meeting_id=session_id,
            job_id=str(job["id"]),
            generation_id=str(job.get("generation_id") or "") or None,
            timings=result.get("timings"),
            provider_attempt_count=max(
                1,
                int(result.get("provider_attempt_count") or 1),
            ),
        )

        suggestion, candidate_id, card = self._build_durable_suggestion_card(
            result,
            claimed,
            preview,
            evidence_context,
            config,
        )

        self._commit_durable_suggestion_card(candidate_id, claim_id, suggestion, card, session_id)
        self._record_llm_usage(
            session_id,
            purpose="auto_suggestion",
            config=config,
            usage=dict(result.get("usage") or {}),
        )
        self._mark_v2_job_stage(job, "validated", attributes={"card_count": 1})
        self._mark_v2_job_stage(
            job,
            "event_emitted",
            attributes={"suggestion_id": suggestion["suggestion_id"]},
        )
        return {**result, "generated_card_count": 1, "card": card}

    async def _execute_claimed_suggestion_job(self, session_id, job, claim_id, claimed):
        record = self._get_asr_live_record_for_derivation(session_id)
        runtime_policy = self._current_auto_suggestion_runtime_policy()
        record, _status = self._persist_auto_suggestion_runtime_policy(
            session_id,
            runtime_policy,
        )
        if not runtime_policy["enabled"]:
            return {"generated_card_count": 0, "reason": "disabled_by_setting"}

        config, evidence_segment_id, previews = self._select_durable_suggestion_previews(session_id, job, record)
        if not previews:
            return {"generated_card_count": 0, "reason": "no_candidate_for_final"}

        record = self._claim_durable_suggestion(previews, config, claim_id, claimed, session_id)
        if not claimed:
            status = auto_suggestion_orchestrator.status_from_record(record)
            return {
                "generated_card_count": 0,
                "reason": str(status.get("last_suppression_reason") or "no_candidate"),
            }

        preview, evidence_context, messages, provider = self._durable_suggestion_provider(claimed, config)
        result = await self._stream_claimed_suggestion(job, messages, provider, claimed, claim_id, session_id)

        return self._publish_durable_suggestion(
            job,
            session_id,
            result,
            claimed,
            preview,
            evidence_context,
            config,
            claim_id,
        )
