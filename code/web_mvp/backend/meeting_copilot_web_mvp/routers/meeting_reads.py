from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from meeting_copilot_web_mvp.asr_semantic_quality import BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER
from meeting_copilot_web_mvp.v2_persistence import MeetingDeletedError

from ..services.live_history import _asr_live_event_source_metadata, _effective_asr_degradation_reasons
from ..services.meeting_metadata import _v2_snapshot_with_meeting_metadata
from .knowledge_closure import require_local_workspace


class MeetingReadsMixin:
    def list_v2_meetings(
        self,
        limit: int = 100,
        query: str = "",
        status: str = "all",
        project_id: str | None = None,
        before_updated_at_ms: int | None = None,
        before_meeting_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            page = self._require_v2_persistence().list_meetings_page(
                limit=limit,
                query=query,
                status=status,
                project_id=project_id,
                before_updated_at_ms=before_updated_at_ms,
                before_meeting_id=before_meeting_id,
            )
            for meeting in page["meetings"]:
                if meeting.get("import_job") and (
                    meeting["import_job"]["status"] == "failed"
                    or meeting["import_job"].get("error_class") == "user_deferred"
                ):
                    meeting["import_job"] = self._public_import_job(meeting["import_job"])
            return page
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_v2_meeting_snapshot(
        self,
        meeting_id: str,
        segment_limit: int = 500,
    ) -> dict[str, Any]:
        try:
            snapshot = _v2_snapshot_with_meeting_metadata(
                self._require_v2_persistence(),
                meeting_id,
                segment_limit=segment_limit,
            )
            snapshot = self._decorate_v2_snapshot(snapshot, meeting_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            live_record = self.asr_live_repo.get(meeting_id)
        except KeyError:
            return snapshot
        if live_record.get("session_id") != meeting_id:
            return snapshot
        event_source = _asr_live_event_source_metadata(live_record)
        has_effective_transcript = bool(event_source.get("non_empty_transcript"))
        reason_source = (
            list(event_source.get("degradation_reasons") or [])
            if has_effective_transcript
            else _effective_asr_degradation_reasons(live_record)
        )
        degradation_reasons = [
            str(reason)
            for reason in reason_source
            if str(reason)
            in {
                "asr_semantic_quality_blocked",
                "asr_no_final",
                "asr_final_empty",
                "stream_interrupted",
            }
        ]
        if has_effective_transcript:
            formal_status = (
                "suppressed_by_asr_semantic_quality"
                if (event_source.get("asr_semantic_quality") or {}).get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER
                else "available"
            )
        else:
            formal_status = str(live_record.get("formal_derivation_status") or "").strip()
            if not formal_status:
                formal_status = (
                    "suppressed_by_asr_semantic_quality"
                    if "asr_semantic_quality_blocked" in degradation_reasons
                    else "available"
                )
        diagnostics = dict(snapshot.get("diagnostics") or {})
        diagnostics["formal_derivation_status"] = formal_status
        diagnostics["degradation_reasons"] = degradation_reasons
        diagnostics["transcript_backfill"] = dict(live_record.get("transcript_backfill") or {}) or None
        return {**snapshot, "diagnostics": diagnostics}

    def list_v2_agent_work_items(
        self,
        meeting_id: str,
        state: str | None = None,
        kind: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        """Expose the durable PI business state separately from event history."""

        try:
            items = self._require_v2_persistence().list_agent_work_items(
                meeting_id,
                state=state,
                kind=kind,
                limit=limit,
            )
        except MeetingDeletedError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"meeting_id": meeting_id, "items": items}

    def update_v2_agent_work_item(
        self,
        meeting_id: str,
        work_item_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            persistence = self._require_v2_persistence()
            existing = persistence.get_agent_work_item(meeting_id, work_item_id)
            if existing.get("kind") == "discussion":
                item = persistence.update_discussion_context(
                    meeting_id=meeting_id,
                    work_item_id=work_item_id,
                    expected_version=payload.get("expected_version"),
                    now_ms=time.time_ns() // 1_000_000,
                    context_patch=payload.get("context"),
                    state=str(payload.get("state") or payload.get("action") or "").strip().lower() or None,
                    title=payload.get("title"),
                )
                return {"work_item": item}
            item = persistence.update_agent_work_item_state(
                meeting_id=meeting_id,
                work_item_id=work_item_id,
                state=str(payload.get("state") or payload.get("action") or "").strip().lower(),
                now_ms=time.time_ns() // 1_000_000,
                expected_version=(
                    int(payload["expected_version"]) if payload.get("expected_version") is not None else None
                ),
                failure_reason=(str(payload.get("failure_reason") or "").strip() or None),
            )
        except MeetingDeletedError as exc:
            raise HTTPException(status_code=410, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"work_item": item}

    def get_v2_meeting_acceptance_evidence(
        self,
        meeting_id: str,
        max_segments: int = 10_000,
        max_events: int = 10_000,
    ) -> dict[str, Any]:
        """Return one revision-pinned bundle for acceptance and replay tools."""

        try:
            capture = self._require_v2_persistence().capture_acceptance_evidence(
                meeting_id,
                max_segments=max_segments,
                max_events=max_events,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        # Return the captured payload unchanged: mutating or enriching rows
        # after the read transaction would invalidate ``capture_sha256`` and
        # could mix a newer job/Provider view into the pinned revision.
        return capture

    def get_v2_meeting_transcript(
        self,
        meeting_id: str,
        after_transcript_seq: int = 0,
        limit: int = 200,
        include_source_duplicates: bool = False,
    ) -> dict[str, Any]:
        try:
            return self._require_v2_persistence().list_transcript_segments(
                meeting_id,
                after_transcript_seq=after_transcript_seq,
                limit=limit,
                include_source_duplicates=include_source_duplicates,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_v2_meeting_semantic_paragraphs(self, meeting_id: str) -> dict[str, Any]:
        try:
            return self._require_v2_persistence().list_semantic_paragraphs(meeting_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def get_v2_meeting_chapters(self, meeting_id: str, query: str = "") -> dict[str, Any]:
        try:
            return self._require_v2_persistence().list_chapters(meeting_id, query=query)
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def register_meeting_reads(self, router: APIRouter) -> None:
        router.get("/v2/meetings", dependencies=[Depends(require_local_workspace)])(self.list_v2_meetings)
        router.get("/v2/meetings/{meeting_id}/snapshot")(self.get_v2_meeting_snapshot)
        router.get("/v2/meetings/{meeting_id}/work-items")(self.list_v2_agent_work_items)
        router.patch("/v2/meetings/{meeting_id}/work-items/{work_item_id}")(self.update_v2_agent_work_item)
        router.get("/v2/meetings/{meeting_id}/acceptance-evidence")(self.get_v2_meeting_acceptance_evidence)
        router.get("/v2/meetings/{meeting_id}/transcript")(self.get_v2_meeting_transcript)
        router.get("/v2/meetings/{meeting_id}/semantic-paragraphs")(self.get_v2_meeting_semantic_paragraphs)
        router.get("/v2/meetings/{meeting_id}/chapters")(self.get_v2_meeting_chapters)
