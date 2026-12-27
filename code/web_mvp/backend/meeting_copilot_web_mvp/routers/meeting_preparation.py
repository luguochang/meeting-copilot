from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..services.derivation_policy import _ensure_llm_provider_allowed_for_derivation


class MeetingPreparationMixin:
    def get_v2_meeting_preparation(self, meeting_id: str) -> dict[str, Any]:
        store = self._require_meeting_preparation_store()
        try:
            preparation = store.get(meeting_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if preparation is None:
            return {
                "meeting_id": meeting_id,
                "hotwords": [],
                "input_source": "microphone",
                "input_device_id": None,
                "input_device_name": None,
                "notice_acknowledged": False,
                "preset_id": "general",
                "meeting_goal": None,
                "participant_role": None,
                "focus_points": [],
                "output_format": "standard",
                "proactive_suggestion_policy": "low_frequency",
                "live_analysis_profile": "legacy",
                "correction_mode": "llm_only",
                "version": 0,
                "updated_at_ms": 0,
            }
        return preparation.to_dict()

    def get_v2_meeting_preparation_versions(self, meeting_id: str) -> dict[str, Any]:
        store = self._require_meeting_preparation_store()
        try:
            versions = store.list_versions(meeting_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            "meeting_id": meeting_id,
            "versions": [version.to_dict() for version in versions],
        }

    async def _run_project_reconcile_with_admission(self, callback, payload, job):
        from ..project_reconcile_admission import execute_reconcile

        return await execute_reconcile(
            callback,
            payload,
            job,
            lanes=self.llm_lane_locks,
            provider_lanes=self.provider_lane_registry,
            enforce_budget=self._enforce_llm_budget,
            record_usage=self._record_llm_usage,
            validate_config=lambda config: _ensure_llm_provider_allowed_for_derivation(
                config, allow_non_acceptance_execution=False
            ),
        )

    def register_meeting_preparation(self, router: APIRouter) -> None:
        router.get("/v2/meetings/{meeting_id}/preparation")(self.get_v2_meeting_preparation)
        router.get("/v2/meetings/{meeting_id}/preparation/versions")(self.get_v2_meeting_preparation_versions)
