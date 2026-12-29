from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException


class QuestionsMixin:
    def get_v2_ask_threads(self, meeting_id: str) -> dict[str, Any]:
        try:
            return self._require_v2_persistence().list_ask_threads(meeting_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None

    def patch_v2_ask_message(self, meeting_id: str, message_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            message = self._require_v2_persistence().pin_ask_message(
                meeting_id,
                message_id,
                payload.get("pinned_kind"),
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"message": message}

    def register_questions(self, router: APIRouter) -> None:
        router.get("/v2/meetings/{meeting_id}/ask/threads")(self.get_v2_ask_threads)
        router.patch("/v2/meetings/{meeting_id}/ask/messages/{message_id}")(self.patch_v2_ask_message)
        router.post("/v2/meetings/{meeting_id}/coach/request", status_code=202)(self.request_v2_realtime_coach)
        router.post("/v2/meetings/{meeting_id}/coach/requests", status_code=202)(self.request_copilot_help)
        router.patch("/v2/meetings/{meeting_id}/coach/automatic")(self.patch_copilot_automatic)
        router.post("/v2/meetings/{meeting_id}/ask/stream")(self.stream_v2_ask_ai)
