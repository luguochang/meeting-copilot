from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Response
from meeting_copilot_core.session_snapshot import build_markdown_report

from meeting_copilot_web_mvp.asr_live_report import build_asr_live_draft_review, render_asr_live_draft_markdown
from meeting_copilot_web_mvp.repository import CardStatusTransitionError

from ..schemas.sessions import UpdateCardStatusRequest


class SessionManagementMixin:
    def get_asr_live_session_draft(self, session_id: str) -> dict[str, Any]:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return build_asr_live_draft_review(record)

    def get_asr_live_session_draft_markdown(self, session_id: str) -> Response:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        review = build_asr_live_draft_review(record)
        return Response(
            content=render_asr_live_draft_markdown(review),
            media_type="text/markdown; charset=utf-8",
        )

    def update_card_status(
        self,
        session_id: str,
        card_id: str,
        payload: UpdateCardStatusRequest,
    ) -> dict[str, Any]:
        try:
            return self.repo.set_card_status(session_id, card_id, payload.status)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except CardStatusTransitionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_markdown_report(self, session_id: str) -> Response:
        try:
            snapshot = self.repo.snapshot(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(
            content=build_markdown_report(snapshot),
            media_type="text/markdown; charset=utf-8",
        )

    def register_session_management(self, router: APIRouter) -> None:
        router.delete("/live/asr/sessions/{session_id}")(self.delete_asr_live_session)
        router.get("/live/asr/sessions/{session_id}/draft")(self.get_asr_live_session_draft)
        router.get("/live/asr/sessions/{session_id}/draft.md")(self.get_asr_live_session_draft_markdown)
        router.patch("/sessions/{session_id}/cards/{card_id}/status")(self.update_card_status)
        router.get("/sessions/{session_id}/report.md")(self.get_markdown_report)
        router.delete("/sessions/{session_id}", status_code=204)(self.delete_session)
