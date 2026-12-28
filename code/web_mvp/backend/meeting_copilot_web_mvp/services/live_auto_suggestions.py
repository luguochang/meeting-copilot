from __future__ import annotations

import time
import uuid
from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import (
    auto_suggestion_orchestrator,
    llm_service,
    realtime_transcript_correction,
)
from meeting_copilot_web_mvp import (
    metrics as _metrics,
)

from .derivation_policy import _ensure_llm_provider_allowed_for_derivation
from .execution_previews import _execution_previews_from_record
from .live_history import _enabled_llm_execution_blockers


class LiveAutoSuggestionsMixin:
    def run_asr_live_session_auto_suggestions_once(self, session_id: str) -> dict[str, Any]:
        lane_lease = self.llm_lane_locks.try_acquire(session_id, "suggestion")
        if lane_lease is None:
            record = self._get_asr_live_record_for_derivation(session_id)
            return {
                "session_id": session_id,
                "status": auto_suggestion_orchestrator.status_from_record(record),
                "generated_card_count": 0,
                "suppressed_count": 0,
                "runs": [],
                "suggestion_cards": list(record.get("suggestion_cards") or []),
                "transcript_revisions": [],
                "reason": "in_flight",
            }
        try:
            self._get_asr_live_record_for_derivation(session_id)
            runtime_policy = self._current_auto_suggestion_runtime_policy()
            correction_enabled = bool(self._current_settings()["asr"]["l2_correction_enabled"])
            record, _status = self._persist_auto_suggestion_runtime_policy(
                session_id,
                runtime_policy,
            )
            if not runtime_policy["enabled"]:
                return self._disabled_suggestion_response(session_id)
            self._check_initial_suggestion_budget(session_id)
            config = self._automatic_suggestion_config(session_id)
            claim_id, claimed, record = self._claim_live_suggestion_preview(config, session_id)
            if not claimed:
                return self._unclaimed_suggestion_response(record, session_id)
            return self._run_and_project_live_suggestion(
                record,
                claimed,
                config,
                correction_enabled,
                claim_id,
                session_id,
            )
        finally:
            lane_lease.release()

    def _disabled_suggestion_response(self, session_id):

        def suppress_disabled(latest: dict[str, Any]) -> dict[str, Any]:
            updated, _status = auto_suggestion_orchestrator.suppress(
                latest,
                reason="disabled_by_setting",
                now_ms=int(time.time() * 1_000),
            )
            return updated

        updated = self.asr_live_repo.update(session_id, suppress_disabled)
        status = auto_suggestion_orchestrator.status_from_record(updated)
        return {
            "session_id": session_id,
            "status": status,
            "generated_card_count": 0,
            "suppressed_count": len(status.get("suppressed") or []),
            "runs": [],
            "suggestion_cards": list(updated.get("suggestion_cards") or []),
            "transcript_revisions": [],
            "reason": "disabled_by_setting",
        }

    def _check_initial_suggestion_budget(self, session_id):
        try:
            self._enforce_llm_budget(
                session_id,
                purpose="auto_suggestion",
                config=None,
            )
        except HTTPException:

            def suppress_degradation(latest: dict[str, Any]) -> dict[str, Any]:
                updated, _status = auto_suggestion_orchestrator.suppress(
                    latest,
                    reason="disabled_by_degradation",
                    now_ms=int(time.time() * 1_000),
                )
                return updated

            self.asr_live_repo.update(session_id, suppress_degradation)
            raise

    def _automatic_suggestion_config(self, session_id):
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "llm_provider_not_configured",
                    "purpose": "auto_suggestion",
                },
            )
        config = llm_service.realtime_config(config)
        _ensure_llm_provider_allowed_for_derivation(
            config,
            allow_non_acceptance_execution=False,
        )
        try:
            self._enforce_llm_budget(
                session_id,
                purpose="auto_suggestion",
                config=config,
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            if detail.get("error") == "llm_budget_exceeded":

                def suppress_budget(latest: dict[str, Any]) -> dict[str, Any]:
                    updated, _status = auto_suggestion_orchestrator.suppress(
                        latest,
                        reason="budget_blocked",
                        now_ms=int(time.time() * 1_000),
                    )
                    return updated

                self.asr_live_repo.update(session_id, suppress_budget)
            raise
        return config

    def _claim_live_suggestion_preview(self, config, session_id):
        claim_id = f"auto_claim_{uuid.uuid4().hex}"
        claimed: dict[str, Any] = {}

        def claim_latest(latest: dict[str, Any]) -> dict[str, Any]:
            claimed_record, _claimed_status, claim = auto_suggestion_orchestrator.claim_candidate(
                latest,
                previews=_execution_previews_from_record(latest),
                config=config,
                acceptance_blockers=_enabled_llm_execution_blockers(latest),
                claim_id=claim_id,
                now_ms=int(time.time() * 1_000),
            )
            if claim is not None:
                claimed.update(claim)
            return claimed_record

        record = self.asr_live_repo.update(session_id, claim_latest)
        return claim_id, claimed, record

    def _unclaimed_suggestion_response(self, record, session_id):
        status = auto_suggestion_orchestrator.status_from_record(record)
        suppression_reason = str(status.get("last_suppression_reason") or "")
        return {
            "session_id": session_id,
            "status": status,
            "generated_card_count": 0,
            "suppressed_count": len(status.get("suppressed") or []),
            "runs": [],
            "suggestion_cards": list(record.get("suggestion_cards") or []),
            "transcript_revisions": [],
            "reason": ("in_flight" if status.get("status") == "in_flight" else suppression_reason or "no_candidate"),
        }

    def _merge_automatic_suggestion_status(self, computed, latest_status, candidate_id):
        computed_status = auto_suggestion_orchestrator.status_from_record(computed)
        merged_status = {
            **latest_status,
            **computed_status,
            "processed_candidate_ids": auto_suggestion_orchestrator.order_preserving_union(
                list(latest_status.get("processed_candidate_ids") or []),
                list(computed_status.get("processed_candidate_ids") or []),
            ),
            "call_timestamps_ms": sorted(
                set(latest_status.get("call_timestamps_ms") or []).union(
                    computed_status.get("call_timestamps_ms") or []
                )
            ),
            "suppressed": [
                *list(latest_status.get("suppressed") or []),
                *[
                    item
                    for item in list(computed_status.get("suppressed") or [])
                    if item not in list(latest_status.get("suppressed") or [])
                ],
            ],
            "terminal_failed_candidate_ids": auto_suggestion_orchestrator.order_preserving_union(
                list(latest_status.get("terminal_failed_candidate_ids") or []),
                list(computed_status.get("terminal_failed_candidate_ids") or []),
            ),
            "candidate_attempt_counts": {
                **dict(latest_status.get("candidate_attempt_counts") or {}),
                **dict(computed_status.get("candidate_attempt_counts") or {}),
            },
            "candidate_reservations": {
                **dict(latest_status.get("candidate_reservations") or {}),
                candidate_id: dict((computed_status.get("candidate_reservations") or {}).get(candidate_id) or {}),
            },
        }
        merged_status["paused"] = bool(latest_status.get("paused"))
        if merged_status["paused"]:
            merged_status["status"] = "paused"
        return merged_status

    def _persist_computed_suggestion_cards(self, claimed, claim_id, computed, transcript_revisions, session_id):
        def merge_latest(latest: dict[str, Any]) -> dict[str, Any]:
            candidate_id = str(claimed["candidate_id"])
            latest_status = auto_suggestion_orchestrator.status_from_record(latest)
            latest_reservation = dict((latest_status.get("candidate_reservations") or {}).get(candidate_id) or {})
            if (
                str(latest_reservation.get("claim_id") or "") != claim_id
                or latest_reservation.get("status") != "reserved"
            ):
                return latest
            latest_cards = list(latest.get("suggestion_cards") or [])
            latest_card_ids = {str(card.get("card_id") or "") for card in latest_cards}
            for card in list(computed.get("suggestion_cards") or []):
                card_id = str(card.get("card_id") or "")
                if card_id and card_id not in latest_card_ids:
                    latest_cards.append(dict(card))
                    latest_card_ids.add(card_id)
            merged_status = self._merge_automatic_suggestion_status(computed, latest_status, candidate_id)
            merged = {
                **latest,
                "suggestion_cards": latest_cards,
                "auto_suggestion": auto_suggestion_orchestrator.persistable_status(merged_status),
            }
            computed_correction_status = dict(computed.get("realtime_transcript_correction") or {})
            if transcript_revisions or computed_correction_status:
                latest_correction_status = dict(latest.get("realtime_transcript_correction") or {})
                merged_correction_status = {
                    **latest_correction_status,
                    **computed_correction_status,
                }
                for field in (
                    "processed_segment_ids",
                    "revised_segment_ids",
                    "combined_attempted_segment_ids",
                    "combined_no_revision_needed_segment_ids",
                    "combined_rejected_segment_ids",
                ):
                    merged_correction_status[field] = sorted(
                        set(latest_correction_status.get(field) or []).union(
                            computed_correction_status.get(field) or []
                        )
                    )
                merged = realtime_transcript_correction.apply_revision_events(
                    merged,
                    transcript_revisions,
                    status=merged_correction_status,
                )
            return merged

        updated = self.asr_live_repo.update(session_id, merge_latest)
        return updated

    def _run_and_project_live_suggestion(self, record, claimed, config, correction_enabled, claim_id, session_id):
        computed, _computed_status, runs = auto_suggestion_orchestrator.run_once(
            record,
            previews=[dict(claimed["preview"])],
            config=config,
            acceptance_blockers=_enabled_llm_execution_blockers(record),
            correction_enabled=correction_enabled,
            claimed_candidate_id=str(claimed["candidate_id"]),
            claim_id=claim_id,
        )
        for run in runs:
            self._record_llm_usage(
                session_id,
                purpose="auto_suggestion",
                config=config,
                usage=run.get("llm_usage"),
            )
        transcript_revisions = [
            dict(run["transcript_revision"]) for run in runs if isinstance(run.get("transcript_revision"), dict)
        ]

        updated = self._persist_computed_suggestion_cards(
            claimed,
            claim_id,
            computed,
            transcript_revisions,
            session_id,
        )
        status = auto_suggestion_orchestrator.status_from_record(updated)
        cards = [
            dict(run["card"])
            for run in runs
            if run.get("run_status") == "completed" and isinstance(run.get("card"), dict)
        ]
        _metrics.metrics.inc("llm_calls", len(runs))
        _metrics.metrics.inc("cards_created", len(cards))
        return {
            "session_id": session_id,
            "status": status,
            "generated_card_count": len(cards),
            "suppressed_count": len(status.get("suppressed") or []),
            "runs": runs,
            "suggestion_cards": list(updated.get("suggestion_cards") or []),
            "transcript_revisions": transcript_revisions,
        }
