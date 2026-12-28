from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import correction_budget_policy, llm_service, realtime_transcript_correction

from ..schemas.sessions import RunRealtimeCorrectionsRequest, _DurableCorrectionRequest
from .app_constants import _log
from .correction_audit import _correction_blocker_error_code_for_blockers
from .derivation_policy import _ensure_llm_provider_allowed_for_derivation, _realtime_correction_blockers


class _LiveCorrectionBatch:
    anchor_segment_id: str
    record: dict[str, Any]
    now_wall_clock_ms: int
    config: Any
    audit_metadata: dict[str, Any]
    reservation: dict[str, Any]
    reservation_action: str
    batch_id: str
    gate: dict[str, Any]
    retry_count: int
    segment_ids: list[str]
    final_events: list[dict[str, Any]]
    claim_result: dict[str, Any]
    availability_permit: Any


class LiveRealtimeCorrectionMixin:
    async def _run_asr_live_session_realtime_corrections_async(
        self,
        session_id: str,
        payload: RunRealtimeCorrectionsRequest,
        *,
        provider_runner: Any | None = None,
    ) -> dict[str, Any]:
        batch = _LiveCorrectionBatch()
        batch.anchor_segment_id = payload.anchor_segment_id if isinstance(payload, _DurableCorrectionRequest) else ""
        batch.record = self._get_asr_live_record_for_derivation(session_id)
        if not self._current_settings()["asr"]["l2_correction_enabled"]:
            return self._correction_disabled_response(session_id, batch)
        lane_lease = self.llm_lane_locks.try_acquire(session_id, "correction")
        if lane_lease is None:
            return self._correction_lane_occupied_response(batch, session_id)
        provider_lease = self.provider_lane_registry.try_acquire_correction()
        if provider_lease is None:
            return self._correction_provider_busy_response(lane_lease, batch, session_id)
        batch.availability_permit = None
        try:
            return await self._run_eligible_live_correction(batch, session_id, payload, provider_runner)
        finally:
            try:
                if batch.availability_permit is not None:
                    batch.availability_permit.release()
            finally:
                try:
                    provider_lease.release()
                finally:
                    lane_lease.release()

    def _correction_disabled_response(self, session_id, batch):
        return {
            "session_id": session_id,
            "called": False,
            "gate": {
                "eligible": False,
                "reason": "disabled_by_setting",
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            },
            "status": dict(batch.record.get("realtime_transcript_correction") or {}),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    def _correction_lane_occupied_response(self, batch, session_id):
        batch.record = self._get_asr_live_record_for_derivation(session_id)
        return {
            "session_id": session_id,
            "called": False,
            "gate": {
                "eligible": False,
                "reason": "in_flight",
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            },
            "status": dict(batch.record.get("realtime_transcript_correction") or {}),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    def _correction_provider_busy_response(self, lane_lease, batch, session_id):
        lane_lease.release()
        batch.record = self._get_asr_live_record_for_derivation(session_id)
        return {
            "session_id": session_id,
            "called": False,
            "gate": {
                "eligible": False,
                "reason": "correction_lane_at_capacity",
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            },
            "status": dict(batch.record.get("realtime_transcript_correction") or {}),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    def _check_live_correction_provider(self, batch, session_id):
        batch.record = self._get_asr_live_record_for_derivation(session_id)
        blockers = _realtime_correction_blockers(batch.record)
        if blockers:
            blocker_error = HTTPException(
                status_code=409,
                detail=f"ASR live session {session_id} is not eligible for realtime correction; blockers: {', '.join(blockers)}",
            )
            # Keep the route's existing 409 detail, while giving the
            # durable handler a bounded, secret-free classification.
            blocker_error.blockers = tuple(blockers)
            blocker_error.durable_error_class = _correction_blocker_error_code_for_blockers(blockers)
            raise blocker_error
        batch.config = llm_service.LlmConfig.from_env()
        if batch.config is None:
            raise HTTPException(
                status_code=422,
                detail="Realtime correction requires LLM_GATEWAY_BASE_URL / LLM_GATEWAY_API_KEY",
            )
        batch.config = llm_service.correction_config(batch.config)
        _ensure_llm_provider_allowed_for_derivation(batch.config, allow_non_acceptance_execution=False)
        correction_pricing = correction_budget_policy.correction_pricing_decision(is_mock=batch.config.is_mock)
        if not correction_pricing.allowed:
            _log.warning(
                "realtime.correction.disabled",
                session_id=session_id,
                reason=correction_pricing.reason,
                pricing_mode=correction_pricing.pricing_mode,
            )
            raise HTTPException(
                status_code=503,
                detail={
                    "error": correction_pricing.reason,
                    "purpose": "realtime_transcript_correction",
                    "pricingMode": correction_pricing.pricing_mode,
                },
            )
        batch.audit_metadata = llm_service.provider_audit_metadata(
            batch.config,
            purpose="realtime_transcript_correction",
            provider_lane="correction",
            model_source=str(batch.config.correction_model_source),
        )
        self._enforce_llm_budget(
            session_id,
            purpose="realtime_transcript_correction",
            config=batch.config,
        )

    async def _execute_reserved_correction(self, batch, payload, session_id, provider_runner):
        batch.claim_result: dict[str, Any] = {}

        self._claim_current_correction_reservation(batch, payload, session_id)
        owned_reservation = dict((batch.record.get("realtime_transcript_correction") or {}).get("reservation") or {})
        if (
            not batch.claim_result.get("claimed")
            or str(owned_reservation.get("batch_id") or "") != batch.batch_id
            or owned_reservation.get("status") != "reserved"
        ):
            return self._unowned_correction_response(batch, owned_reservation, session_id)
        attempt = self._prepare_owned_correction_attempt(batch)
        await self._execute_owned_correction_provider(attempt, session_id, batch, provider_runner)
        return self._publish_correction_outcome(attempt, batch, session_id)

    async def _run_eligible_live_correction(self, batch, session_id, payload, provider_runner):
        self._check_live_correction_provider(batch, session_id)
        self._read_correction_reservation(batch)
        if batch.reservation_action == "in_flight":
            return self._reserved_live_correction_response(session_id, batch)
        if batch.reservation_action == "expired_terminal":
            return self._expire_live_correction_reservation(batch, session_id)

        self._prepare_correction_gate(batch, payload)

        if not batch.gate["eligible"]:
            return self._ineligible_correction_response(batch, session_id, payload)

        if not batch.final_events or len(batch.final_events) != len(batch.segment_ids):
            raise HTTPException(
                status_code=409,
                detail="Realtime correction reservation no longer matches persisted final segments",
            )
        # No-op/capacity/budget gates are not Provider health probes. Admit
        # only an eligible batch, before reserving it; an open circuit must
        # not leave a reserved batch or consume a durable actual attempt.
        batch.availability_permit = self.correction_availability.admit_or_defer(batch.config)
        return await self._execute_reserved_correction(batch, payload, session_id, provider_runner)
