from __future__ import annotations

from fastapi import APIRouter


class ReviewDeliveryMixin:
    def register_review_delivery(self, router: APIRouter) -> None:
        router.post("/v2/meetings/{meeting_id}/transcript/correction/retry", status_code=202)(
            self.retry_v2_transcript_correction
        )
        router.get("/v2/meetings/{meeting_id}/export")(self.export_v2_meeting)
