from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException


class MeetingEndMixin:
    def save_v2_suggestion_feedback(
        self,
        meeting_id: str,
        suggestion_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        try:
            suggestion = persistence.save_suggestion_feedback(
                meeting_id=meeting_id,
                suggestion_id=suggestion_id,
                feedback=str(payload.get("feedback") or ""),
                now_ms=time.time_ns() // 1_000_000,
                correlation_id=meeting_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"suggestion": suggestion}

    def register_meeting_end(self, router: APIRouter) -> None:
        router.post("/v2/meetings/{meeting_id}/end")(self.end_v2_meeting)
        router.put("/v2/meetings/{meeting_id}/suggestions/{suggestion_id}/feedback")(self.save_v2_suggestion_feedback)
