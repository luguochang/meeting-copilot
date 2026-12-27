from __future__ import annotations

from typing import Any

from fastapi import APIRouter


class MeetingEventsMixin:
    def get_v2_meeting_traces(self, meeting_id: str) -> dict[str, Any]:
        traces = [trace.to_dict() for trace in self.pipeline_traces.find(meeting_id=meeting_id)]
        return {"meeting_id": meeting_id, "traces": traces}

    def register_meeting_events(self, router: APIRouter) -> None:
        router.delete("/v2/meetings/{meeting_id}")(self.delete_v2_meeting)
        router.get("/v2/meetings/{meeting_id}/events")(self.get_v2_meeting_events)
        router.get("/v2/meetings/{meeting_id}/traces")(self.get_v2_meeting_traces)
