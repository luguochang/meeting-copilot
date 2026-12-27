from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..schemas.sessions import CreateLlmExecutionRunsRequest


class LiveAudioMixin:
    def create_asr_live_session_minutes_json(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        """Post-meeting minutes as structured JSON (G5, for Jira/Linear/GitHub)."""
        return self._asr_live_session_minutes_json_response(
            session_id,
            payload,
            allow_non_acceptance_execution=False,
            execution_boundary="production_acceptance_execution",
        )

    def create_demo_asr_live_session_minutes_json(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        """Demo-only structured minutes. Never counts as production acceptance."""
        return self._asr_live_session_minutes_json_response(
            session_id,
            payload,
            allow_non_acceptance_execution=True,
            execution_boundary="demo_non_acceptance_execution",
        )

    def register_live_audio(self, router: APIRouter) -> None:
        router.post("/live/asr/sessions/{session_id}/minutes.json")(self.create_asr_live_session_minutes_json)
        router.post("/live/asr/demo/sessions/{session_id}/minutes.json")(self.create_demo_asr_live_session_minutes_json)
        router.websocket("/live/asr/stream/ws/{session_id}")(self.asr_stream_ws)
        router.post("/live/asr/transcribe-file/sessions", status_code=201)(self.transcribe_file_session)
