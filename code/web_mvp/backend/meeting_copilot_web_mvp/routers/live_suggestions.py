from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from meeting_copilot_web_mvp import asr_correct
from meeting_copilot_web_mvp.correction_provider_availability import CorrectionProviderAvailabilityDeferred

from ..schemas.sessions import RunRealtimeCorrectionsRequest
from ..services.runtime_policy import _run_coroutine_sync


class LiveSuggestionsMixin:
    def run_asr_live_session_realtime_corrections_once(
        self,
        session_id: str,
        payload: RunRealtimeCorrectionsRequest,
    ) -> dict[str, Any]:
        """Compatibility facade for synchronous API/tests and old callers."""

        return _run_coroutine_sync(
            self._run_asr_live_session_realtime_corrections_async(
                session_id,
                payload,
                provider_runner=asr_correct.correct_transcript,
            )
        )

    def run_asr_live_session_realtime_corrections_once_route(
        self,
        session_id: str,
        payload: RunRealtimeCorrectionsRequest,
    ) -> dict[str, Any]:
        try:
            return self.run_asr_live_session_realtime_corrections_once(session_id, payload)
        except CorrectionProviderAvailabilityDeferred as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": type(exc).__name__,
                    "message": exc.snapshot.to_dict()["message"],
                    "retry_after_ms": exc.retry_after_ms,
                    "scope": "correction",
                },
            ) from None

    def register_live_suggestions(self, router: APIRouter) -> None:
        router.post("/live/asr/sessions/{session_id}/auto-suggestions/run-once")(
            self.run_asr_live_session_auto_suggestions_once
        )
        router.post("/live/asr/sessions/{session_id}/realtime-corrections/run-once")(
            self.run_asr_live_session_realtime_corrections_once_route
        )
