from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Response

from meeting_copilot_web_mvp.live_events import build_mock_live_events
from meeting_copilot_web_mvp.live_events import render_sse_events as render_live_sse_events
from meeting_copilot_web_mvp.replay_events import build_replay_events, render_sse_events

from ..schemas.sessions import CreateSessionRequest
from ..services.execution_previews import _live_evaluation, _replay_evaluation


class SessionsMixin:
    def create_session(self, payload: CreateSessionRequest) -> dict[str, Any]:
        try:
            return self.repo.create(
                session_id=payload.session_id,
                transcript_report=payload.transcript_report,
                analysis=payload.analysis,
                state_events=payload.state_events,
                llm_usage=payload.llm_usage,
                degradation_reasons=payload.degradation_reasons,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_session(self, session_id: str) -> dict[str, Any]:
        try:
            return self.repo.snapshot(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_session_events(self, session_id: str) -> dict[str, Any]:
        try:
            snapshot = self.repo.snapshot(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        evaluation_summary = _replay_evaluation(snapshot, self.repo.metadata(session_id))
        return {
            "session_id": session_id,
            "source": "replay_snapshot",
            "events": build_replay_events(snapshot, evaluation_summary=evaluation_summary),
        }

    def get_session_events_sse(self, session_id: str) -> Response:
        try:
            snapshot = self.repo.snapshot(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        evaluation_summary = _replay_evaluation(snapshot, self.repo.metadata(session_id))
        return Response(
            content=render_sse_events(build_replay_events(snapshot, evaluation_summary=evaluation_summary)),
            media_type="text/event-stream; charset=utf-8",
        )

    def get_live_session_events(self, session_id: str) -> dict[str, Any]:
        try:
            snapshot = self.repo.snapshot(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        evaluation_summary = _live_evaluation(snapshot, self.repo.metadata(session_id))
        return {
            "session_id": session_id,
            "source": "live_mock_stream",
            "trace_kind": "live_event",
            "events": build_mock_live_events(snapshot, evaluation_summary=evaluation_summary),
        }

    def get_live_session_events_sse(self, session_id: str) -> Response:
        try:
            snapshot = self.repo.snapshot(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        evaluation_summary = _live_evaluation(snapshot, self.repo.metadata(session_id))
        return Response(
            content=render_live_sse_events(build_mock_live_events(snapshot, evaluation_summary=evaluation_summary)),
            media_type="text/event-stream; charset=utf-8",
        )

    def register_sessions(self, router: APIRouter) -> None:
        router.post("/sessions", status_code=201)(self.create_session)
        router.get("/sessions/{session_id}")(self.get_session)
        router.get("/sessions/{session_id}/events")(self.get_session_events)
        router.get("/sessions/{session_id}/events.sse")(self.get_session_events_sse)
        router.get("/live/sessions/{session_id}/events")(self.get_live_session_events)
        router.get("/live/sessions/{session_id}/events.sse")(self.get_live_session_events_sse)
