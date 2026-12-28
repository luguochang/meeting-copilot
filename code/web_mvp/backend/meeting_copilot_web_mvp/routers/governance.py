from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query


class GovernanceMixin:
    def get_v2_data_governance_settings(self) -> dict[str, Any]:
        return self._require_data_governance().get_settings()

    def patch_v2_data_governance_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        if set(payload) != {"retention_policy"}:
            raise HTTPException(
                status_code=422,
                detail="settings must contain only retention_policy",
            )
        try:
            return self._require_data_governance().set_retention_policy(
                payload["retention_policy"],
                now_ms=time.time_ns() // 1_000_000,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_v2_data_deletion_job(self, job_id: str) -> dict[str, Any]:
        try:
            return self._require_v2_persistence().get_deletion_job(job_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="deletion job not found") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_v2_data_governance_audit(
        self,
        meeting_id: str | None = Query(default=None),
        deletion_job_id: str | None = Query(default=None),
        limit: int = Query(default=200, ge=1, le=1_000),
    ) -> dict[str, Any]:
        try:
            events = self._require_v2_persistence().list_data_governance_audit_events(
                meeting_id=meeting_id,
                deletion_job_id=deletion_job_id,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"events": events}

    def _current_realtime_slo_reports(self) -> dict[str, Any]:
        return self.realtime_slo.report_all(active_traces=self.pipeline_traces.slo_snapshots())

    def get_v2_realtime_ai_slo_reports(self) -> dict[str, Any]:
        return self._current_realtime_slo_reports()

    def get_v2_meeting_realtime_ai_slo(self, meeting_id: str) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        if not persistence.meeting_exists(meeting_id):
            raise HTTPException(status_code=404, detail=f"meeting not found: {meeting_id}")
        report = self.realtime_slo.report(
            meeting_id=meeting_id,
            active_traces=self.pipeline_traces.slo_snapshots(),
        )
        report["token_usage"] = self._meeting_llm_usage_summary(meeting_id)
        return report

    def register_governance(self, router: APIRouter) -> None:
        router.get("/v2/data-governance/settings")(self.get_v2_data_governance_settings)
        router.patch("/v2/data-governance/settings")(self.patch_v2_data_governance_settings)
        router.get("/v2/data-governance/deletions/{job_id}")(self.get_v2_data_deletion_job)
        router.get("/v2/data-governance/audit")(self.get_v2_data_governance_audit)
        router.get("/v2/diagnostics/realtime-ai-slo")(self.get_v2_realtime_ai_slo_reports)
        router.get("/v2/meetings/{meeting_id}/realtime-ai-slo")(self.get_v2_meeting_realtime_ai_slo)
