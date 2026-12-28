from __future__ import annotations

import json
import time
from typing import Any

from fastapi import HTTPException, Query, Response

from meeting_copilot_web_mvp import realtime_transcript_correction
from meeting_copilot_web_mvp.docx_export import render_docx
from meeting_copilot_web_mvp.repository import SESSION_ID_PATTERN
from meeting_copilot_web_mvp.v2_persistence import transcript_evidence_hash

from .app_constants import V2_END_ASR_FINALIZATION_POLL_S, V2_END_ASR_FINALIZATION_TIMEOUT_S, _log
from .export_download import _v2_export_content_disposition, _v2_export_download_response, _v2_export_problem
from .export_payload import _render_v2_export_markdown, _v2_export_payload
from .meeting_metadata import _live_asr_record_is_finalized


class MeetingCompletionMixin:
    def retry_v2_transcript_correction(self, meeting_id: str) -> dict[str, Any]:
        """Retry failed transcript correction without touching raw ASR facts."""

        persistence = self._require_v2_persistence()
        result = self._queue_transcript_correction_retry(persistence, meeting_id)

        segment_ids = {
            str(job.get("evidence_segment_id") or "")
            for job in result.get("jobs") or []
            if str(job.get("evidence_segment_id") or "").strip()
        }
        self._reconcile_live_correction_retry(segment_ids, result, persistence, meeting_id)

        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.wake()
        return {
            "created": bool(result.get("created")),
            "reason": result.get("reason"),
            "segment_count": int(result.get("segment_count") or 0),
            "jobs": [
                {
                    "id": job.get("id"),
                    "kind": job.get("kind"),
                    "status": job.get("status"),
                    "evidence_segment_id": job.get("evidence_segment_id"),
                }
                for job in result.get("jobs") or []
            ],
        }

    def _queue_transcript_correction_retry(self, persistence, meeting_id):
        try:
            with self.settings_write_lock:
                availability = self._current_correction_availability()
                state = availability["state"]
                blocked = {
                    "disabled": "请在右上角的 AI 设置中开启「大模型校对」，再返回本场重试。",
                    "unconfigured": "请在右上角的 AI 设置中配置模型，再返回本场重试。",
                    "half_open": "校对服务正在恢复，请稍后刷新校对状态。",
                }.get(state)
                if state == "open" and availability["retry_after_ms"] > 0:
                    blocked = "校对服务暂时不可用，请稍后刷新校对状态。"
                if blocked:
                    persistence.get_meeting(meeting_id)
                    raise HTTPException(
                        409, detail={"error": "correction_retry_unavailable", "state": state, "message": blocked}
                    )
                result = persistence.enqueue_transcript_correction_retry(
                    meeting_id=meeting_id,
                    now_ms=time.time_ns() // 1_000_000,
                )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return result

    def _capture_correction_aliases(self, result, persistence, meeting_id):
        aliases: dict[str, dict[str, Any]] = {}
        for job in result["jobs"]:
            canonical = str(job["evidence_segment_id"])
            parts = canonical.split(":", 2)
            if len(parts) != 3 or parts[0] not in {"microphone", "system_audio"}:
                continue
            try:
                duplicate = persistence.get_transcript_segment(meeting_id, parts[2])
            except KeyError:
                continue
            target = persistence.get_transcript_segment(meeting_id, canonical)
            if (
                duplicate["duplicate_of_segment_id"] == canonical
                and target["revision"] == 1
                and target["source_track"] == parts[0]
                and job["evidence_hash"] == target["evidence_hash"]
                and transcript_evidence_hash(canonical, target["normalized_text"]) == job["evidence_hash"]
                and all(
                    duplicate[key] == target[key] for key in ("text", "normalized_text", "started_at_ms", "ended_at_ms")
                )
            ):
                aliases[parts[2]] = target
        return aliases

    def _reconcile_live_correction_retry(self, segment_ids, result, persistence, meeting_id):
        if segment_ids and result.get("created"):
            try:
                aliases = self._capture_correction_aliases(result, persistence, meeting_id)

                def reset_live_correction_state(latest: dict[str, Any]) -> dict[str, Any]:
                    events, rebound = realtime_transcript_correction.repair_capture_final_ids(
                        latest.get("events") or [],
                        aliases,
                    )
                    reset_ids = segment_ids | rebound
                    status = dict(latest.get("realtime_transcript_correction") or {})
                    for field in (
                        "failed_segment_ids",
                        "terminal_failed_segment_ids",
                        "in_flight_segment_ids",
                        "skipped_segment_ids",
                    ):
                        status[field] = sorted(set(status.get(field) or []).difference(reset_ids))
                    failure_counts = {
                        str(key): int(value or 0)
                        for key, value in dict(status.get("failure_counts") or {}).items()
                        if str(key) not in reset_ids
                    }
                    status["failure_counts"] = failure_counts
                    for field in ("rejected_segment_ids", "processed_segment_ids"):
                        status[field] = sorted(set(status.get(field) or []).difference(reset_ids))
                    status["rejection_reasons"] = {
                        str(key): value
                        for key, value in dict(status.get("rejection_reasons") or {}).items()
                        if str(key) not in reset_ids
                    }
                    status["status"] = "waiting"
                    status["retry_requested_at_ms"] = time.time_ns() // 1_000_000
                    status.pop("reservation", None)
                    return {**latest, "realtime_transcript_correction": status, "events": events}

                self.asr_live_repo.update(meeting_id, reset_live_correction_state)
            except KeyError:
                # V2 transcript facts remain exportable when an old live
                # projection has already been pruned.
                pass

    def export_v2_meeting(
        self,
        meeting_id: str,
        export_format: str = Query("markdown", alias="format"),
    ) -> Response:
        normalized_format, formats = self._resolve_meeting_export_format(meeting_id, export_format)
        persistence = self._require_v2_persistence()
        payload = self._read_meeting_export_payload(persistence, meeting_id, normalized_format)
        extension, media_type = formats[normalized_format]
        try:
            if normalized_format == "markdown":
                content: str | bytes = _render_v2_export_markdown(payload)
            elif normalized_format == "docx":
                content = render_docx(payload)
            else:
                content = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        except Exception as exc:
            _log.warning(
                "meeting.export.generation_failed",
                export_format=normalized_format,
                error_class=type(exc).__name__,
            )
            raise HTTPException(
                status_code=500,
                detail=_v2_export_problem(
                    "export_document_generation_failed",
                    "The meeting document could not be generated.",
                    retryable=True,
                ),
            ) from None
        return self._deliver_meeting_export(payload, extension, content, media_type, normalized_format)

    def _resolve_meeting_export_format(self, meeting_id, export_format):
        if not SESSION_ID_PATTERN.fullmatch(meeting_id):
            raise HTTPException(status_code=422, detail="meeting_id contains unsafe characters")
        normalized_format = str(export_format or "").strip().lower()
        formats = {
            "markdown": ("md", "text/markdown"),
            "docx": (
                "docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ),
            "json": ("json", "application/json"),
        }
        if normalized_format not in formats:
            detail = _v2_export_problem(
                "unsupported_export_format",
                "The requested meeting export format is not supported.",
                retryable=False,
            )
            detail["supported_formats"] = sorted(formats)
            raise HTTPException(status_code=422, detail=detail)
        return normalized_format, formats

    def _read_meeting_export_payload(self, persistence, meeting_id, normalized_format):
        try:
            payload = _v2_export_payload(persistence, meeting_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except Exception as exc:
            _log.warning(
                "meeting.export.storage_failed",
                export_format=normalized_format,
                error_class=type(exc).__name__,
            )
            raise HTTPException(
                status_code=503,
                detail=_v2_export_problem(
                    "export_storage_unavailable",
                    "The local meeting data could not be read for export.",
                    retryable=True,
                ),
            ) from None
        return payload

    def _deliver_meeting_export(self, payload, extension, content, media_type, normalized_format):
        try:
            content_disposition = _v2_export_content_disposition(
                payload["meeting"],
                extension=extension,
            )
            return _v2_export_download_response(
                content,
                media_type=media_type,
                content_disposition=content_disposition,
                extension=extension,
            )
        except Exception as exc:
            _log.warning(
                "meeting.export.download_contract_failed",
                export_format=normalized_format,
                error_class=type(exc).__name__,
            )
            raise HTTPException(
                status_code=500,
                detail=_v2_export_problem(
                    "export_download_contract_failed",
                    "The generated meeting document could not be prepared for download.",
                    retryable=True,
                ),
            ) from None

    def end_v2_meeting(self, meeting_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("action") != "end_and_review":
            raise HTTPException(
                status_code=422,
                detail="action must be end_and_review",
            )
        persistence = self._require_v2_persistence()
        self._await_live_transcript_finalization(meeting_id)
        try:
            meeting = persistence.end_meeting(
                meeting_id=meeting_id,
                now_ms=time.time_ns() // 1_000_000,
                correlation_id=meeting_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        jobs = persistence.list_jobs(meeting_id=meeting_id)
        ended_intelligence_ids = {str(job["id"]) for job in jobs if job.get("kind") == "intelligence"}
        running_intelligence_ids = {
            str(job["id"]) for job in jobs if job.get("kind") == "intelligence" and job.get("status") == "running"
        }
        for job_id in ended_intelligence_ids - running_intelligence_ids:
            self.provider_lane_registry.release_realtime_reservation(job_id)
        self._sync_realtime_provider_reservations()
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.wake()
            # The end transaction may have cancelled the realtime lane while
            # the correction consumer is asleep on its lane-specific event.
            executor.wake("correction")
        return {
            "meeting": meeting,
            "snapshot": self._decorate_v2_snapshot(persistence.get_snapshot(meeting_id), meeting_id),
            "jobs": [job for job in jobs if job["kind"] in {"minutes", "approach", "index"}],
        }

    def _await_live_transcript_finalization(self, meeting_id):
        try:
            live_record = self.asr_live_repo.get(meeting_id)
        except KeyError:
            live_record = None
        if live_record is not None and live_record.get("source") == "live_asr_stream":
            deadline = time.monotonic() + V2_END_ASR_FINALIZATION_TIMEOUT_S
            while True:
                backfill_status = str((live_record.get("transcript_backfill") or {}).get("status") or "")
                if backfill_status == "running":
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(V2_END_ASR_FINALIZATION_POLL_S)
                    live_record = self.asr_live_repo.get(meeting_id)
                    continue
                if _live_asr_record_is_finalized(live_record):
                    break
                if "stream_interrupted" in set(live_record.get("degradation_reasons") or []):
                    break
                if time.monotonic() >= deadline:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "error": "asr_finalization_pending",
                            "message": "Realtime ASR is still finalizing; retry ending the meeting.",
                        },
                    )
                time.sleep(V2_END_ASR_FINALIZATION_POLL_S)
                live_record = self.asr_live_repo.get(meeting_id)
