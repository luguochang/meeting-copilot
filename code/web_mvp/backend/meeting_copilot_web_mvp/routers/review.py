from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException

from meeting_copilot_web_mvp.v2_persistence import ReviewDocumentConflict, SpeakerLabelConflict

from ..schemas.sessions import ReviewGenerationRequest


class ReviewMixin:
    def get_v2_meeting_speakers(self, meeting_id: str) -> dict[str, Any]:
        try:
            return self._require_v2_persistence().list_meeting_speakers(meeting_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def rename_v2_meeting_speaker(
        self,
        meeting_id: str,
        speaker_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        speaker_label = payload.get("speaker_label")
        if not isinstance(speaker_label, str):
            raise HTTPException(status_code=422, detail="speaker_label must be a string")
        try:
            speaker = self._require_v2_persistence().rename_meeting_speaker(
                meeting_id=meeting_id,
                speaker_id=speaker_id,
                speaker_label=speaker_label,
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="speaker not found") from None
        except SpeakerLabelConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"speaker": speaker}

    def get_v2_review_document(self, meeting_id: str, document_kind: str) -> dict[str, Any]:
        kind = self._review_document_kind(document_kind)
        try:
            document = self._require_v2_persistence().get_review_document(meeting_id, kind)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"document": document}

    def save_v2_review_document(
        self,
        meeting_id: str,
        document_kind: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        kind = self._review_document_kind(document_kind)
        try:
            document = self._require_v2_persistence().save_user_final_document(
                meeting_id=meeting_id,
                document_kind=kind,
                expected_revision=int(payload.get("expected_revision") or 0),
                content=payload.get("content_json"),
                now_ms=time.time_ns() // 1_000_000,
            )
        except ReviewDocumentConflict as exc:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "review_document_revision_conflict",
                    "expected_revision": exc.expected_revision,
                    "current_revision": exc.current_revision,
                    "current_document": exc.current_document,
                },
            ) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"document": document}

    def list_v2_review_document_revisions(
        self,
        meeting_id: str,
        document_kind: str,
        limit: int = 100,
    ) -> dict[str, Any]:
        kind = self._review_document_kind(document_kind)
        try:
            revisions = self._require_v2_persistence().list_review_document_revisions(
                meeting_id,
                kind,
                limit=limit,
            )
        except KeyError:
            revisions = []
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"meeting_id": meeting_id, "document_kind": kind, "revisions": revisions}

    def regenerate_v2_review_document(
        self, meeting_id: str, document_kind: str, payload: ReviewGenerationRequest | None = None
    ) -> dict[str, Any]:
        kind = self._review_document_kind(document_kind)
        job_kind = {
            "minutes": "minutes",
            "decisions": "minutes",
            "action_items": "minutes",
            "risks": "minutes",
            "transcript": "index",
        }[kind]
        try:
            result = self._require_v2_persistence().enqueue_review_job(
                meeting_id=meeting_id,
                kind=job_kind,
                observed_job_id=payload.observed_job_id() if payload else None,
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            if str(exc) == "post_meeting_source_ineligible":
                raise HTTPException(409, detail={
                    "error": str(exc), "retryable": False,
                    "message": "原文不足，请先核对会议文字或从保存录音补识别。",
                }) from exc
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.wake()
        return {
            "document_kind": kind,
            "preserve_user_final": True,
            "job": result["job"],
            "created": result["created"],
        }

    def retry_v2_review_job(
        self, meeting_id: str, job_kind: str, payload: ReviewGenerationRequest | None = None
    ) -> dict[str, Any]:
        kind = str(job_kind or "").strip().lower()
        if kind not in {"minutes", "approach", "index"}:
            raise HTTPException(status_code=422, detail="unsupported review job kind")
        try:
            result = self._require_v2_persistence().enqueue_review_job(
                meeting_id=meeting_id,
                kind=kind,
                observed_job_id=payload.observed_job_id() if payload else None,
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            if str(exc) == "post_meeting_source_ineligible":
                raise HTTPException(409, detail={
                    "error": str(exc), "retryable": False,
                    "message": "原文不足，请先核对会议文字或从保存录音补识别。",
                }) from exc
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.wake()
        return {"job": result["job"], "created": result["created"]}

    def register_review(self, router: APIRouter) -> None:
        router.get("/v2/meetings/{meeting_id}/speakers")(self.get_v2_meeting_speakers)
        router.patch("/v2/meetings/{meeting_id}/speakers/{speaker_id}")(self.rename_v2_meeting_speaker)
        router.get("/v2/meetings/{meeting_id}/documents/{document_kind}")(self.get_v2_review_document)
        router.patch("/v2/meetings/{meeting_id}/documents/{document_kind}")(self.save_v2_review_document)
        router.get("/v2/meetings/{meeting_id}/documents/{document_kind}/revisions")(
            self.list_v2_review_document_revisions
        )
        router.post("/v2/meetings/{meeting_id}/documents/{document_kind}/regenerate")(
            self.regenerate_v2_review_document
        )
        router.post("/v2/meetings/{meeting_id}/jobs/{job_kind}/retry")(self.retry_v2_review_job)
