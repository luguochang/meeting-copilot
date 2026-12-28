from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse

from meeting_copilot_web_mvp import audio_assets

from ..schemas.sessions import CreateLlmExecutionRunsRequest
from ..services.live_history import _audio_media_type


class SessionExportsMixin:
    def create_asr_live_session_llm_execution_runs(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        return self._asr_live_session_llm_execution_runs_response(
            session_id,
            payload,
            allow_non_acceptance_execution=False,
            execution_boundary="production_acceptance_execution",
        )

    def create_demo_asr_live_session_llm_execution_runs(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        return self._asr_live_session_llm_execution_runs_response(
            session_id,
            payload,
            allow_non_acceptance_execution=True,
            execution_boundary="demo_non_acceptance_execution",
        )

    def create_asr_live_session_approach_cards(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        return self._asr_live_session_approach_cards_response(
            session_id,
            payload,
            allow_non_acceptance_execution=False,
            execution_boundary="production_acceptance_execution",
        )

    def create_demo_asr_live_session_approach_cards(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        return self._asr_live_session_approach_cards_response(
            session_id,
            payload,
            allow_non_acceptance_execution=True,
            execution_boundary="demo_non_acceptance_execution",
        )

    def create_asr_live_session_minutes(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        return self._asr_live_session_minutes_response(
            session_id,
            payload,
            allow_non_acceptance_execution=False,
            execution_boundary="production_acceptance_execution",
        )

    def create_demo_asr_live_session_minutes(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
    ) -> dict[str, Any]:
        return self._asr_live_session_minutes_response(
            session_id,
            payload,
            allow_non_acceptance_execution=True,
            execution_boundary="demo_non_acceptance_execution",
        )

    def get_asr_live_session_minutes_markdown(self, session_id: str) -> Response:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        minutes = dict(record.get("minutes") or {})
        markdown = str(minutes.get("minutes_md") or "")
        if not markdown:
            raise HTTPException(status_code=404, detail=f"minutes not found for ASR live session: {session_id}")
        return Response(
            content=markdown,
            media_type="text/markdown; charset=utf-8",
            headers=self._attachment_headers(session_id, "minutes.md"),
        )

    def get_asr_live_session_audio(self, session_id: str) -> FileResponse:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if self.data_dir_path is None:
            raise HTTPException(status_code=404, detail=f"audio not found for ASR live session: {session_id}")
        audio = dict(record.get("audio") or {})
        if not audio.get("saved") or not audio.get("relative_path"):
            raise HTTPException(status_code=404, detail=f"audio not found for ASR live session: {session_id}")
        try:
            path = audio_assets.safe_audio_path(self.data_dir_path, str(audio["relative_path"]))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"audio file not found for ASR live session: {session_id}")
        audio_format = str(audio.get("format") or "wav").strip(".").lower() or "wav"
        return FileResponse(
            path,
            media_type=_audio_media_type(audio_format),
            filename=f"{session_id}.audio.{audio_format}",
        )

    def get_asr_live_session_transcript_text(self, session_id: str) -> Response:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        transcript = self._transcript_export_text_from_record(record)
        if not transcript:
            raise HTTPException(status_code=404, detail=f"transcript not found for ASR live session: {session_id}")
        return Response(
            content=transcript + "\n",
            media_type="text/plain; charset=utf-8",
            headers=self._attachment_headers(session_id, "transcript.txt"),
        )

    def register_session_exports(self, router: APIRouter) -> None:
        router.post("/live/asr/sessions/{session_id}/llm-execution-runs")(
            self.create_asr_live_session_llm_execution_runs
        )
        router.post("/live/asr/demo/sessions/{session_id}/llm-execution-runs")(
            self.create_demo_asr_live_session_llm_execution_runs
        )
        router.post("/live/asr/sessions/{session_id}/approach-cards")(self.create_asr_live_session_approach_cards)
        router.post("/live/asr/demo/sessions/{session_id}/approach-cards")(
            self.create_demo_asr_live_session_approach_cards
        )
        router.post("/live/asr/sessions/{session_id}/minutes")(self.create_asr_live_session_minutes)
        router.post("/live/asr/demo/sessions/{session_id}/minutes")(self.create_demo_asr_live_session_minutes)
        router.get("/live/asr/sessions/{session_id}/minutes.md")(self.get_asr_live_session_minutes_markdown)
        router.get("/live/asr/sessions/{session_id}/audio.wav")(self.get_asr_live_session_audio)
        router.get("/live/asr/sessions/{session_id}/transcript.txt")(self.get_asr_live_session_transcript_text)
