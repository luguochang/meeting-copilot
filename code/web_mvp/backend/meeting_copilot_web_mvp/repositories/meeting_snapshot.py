from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Mapping, NamedTuple

from ..recording_status import recording_attempt_failed, recording_needs_assembly
from ..transcript_recovery_persistence import order_transcript_for_reading
from .projection_utils import _capture_freshness_summary, _project_terminal_correction_status
from .review_source import current_review_facts
from .recording_integrity import longest_track_duration_ms, recording_integrity, recording_status
from .validation import _public_job_error_class, _public_job_error_message, _required


class _SnapshotTranscriptPage(NamedTuple):
    last_seq: int
    total_segments: int
    source_duplicate_count: int
    segment_rows: list[sqlite3.Row]


class _SnapshotReviewRows(NamedTuple):
    meeting_row: sqlite3.Row | None
    state: dict[str, Any]
    discussion: dict[str, Any] | None
    jobs: list[dict[str, Any]]
    minutes: dict[str, Any] | None
    approach_row: sqlite3.Row | None
    review_document_rows: list[sqlite3.Row]


class _SnapshotRuntimeRows(NamedTuple):
    intelligence_event: sqlite3.Row | None
    audio_rows: list[sqlite3.Row]
    recording_rows: list[sqlite3.Row]
    import_job_row: sqlite3.Row | None
    realtime_provider_reservations: dict[str, dict[str, Any]]


class MeetingSnapshotMixin:

    def get_snapshot(
        self,
        meeting_id: str,
        *,
        segment_limit: int = 500,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        segment_limit = int(segment_limit)
        if not 1 <= segment_limit <= 1_000:
            raise ValueError("segment_limit must be between 1 and 1000")
        snapshot_now_ms = time.time_ns() // 1_000_000
        with self._lock:
            page = self._snapshot_transcript_page_locked(meeting_id, segment_limit)
            (
                paragraph_rows, paragraph_checkpoint_rows, suggestion_rows,
            ) = self._snapshot_paragraph_and_suggestion_rows_locked(
                meeting_id,
            )
            review = self._snapshot_meeting_and_review_locked(meeting_id)
            runtime = self._snapshot_runtime_rows_locked(meeting_id, snapshot_now_ms)
            integrity = recording_integrity(self._conn, meeting_id, runtime.audio_rows)
        meeting = self._meeting_dict(review.meeting_row) if review.meeting_row is not None else None
        follow_up, intelligence_timing, coach_decision = self._snapshot_intelligence_projection(runtime)
        semantic_paragraphs = self._snapshot_paragraph_projection(paragraph_checkpoint_rows, paragraph_rows)
        review_documents = {str(row["document_kind"]): self._review_document_dict(row) for row in review.review_document_rows}
        snapshot_segments = [self._segment_dict(row) for row in page.segment_rows]
        _project_terminal_correction_status(snapshot_segments,
            meeting_state=str(meeting["state"] if meeting is not None else "unknown"),
            active_correction=any(item["kind"] == "correction" and item["status"] in {"pending", "running", "retry_wait"} for item in review.jobs))
        capture, audio_status, recording_indicator = self._snapshot_capture_status(runtime, meeting, snapshot_now_ms)
        audio_status = recording_status(audio_status, integrity)
        if integrity.get("gaps") and audio_status == "partial_failure":
            recording_indicator = {"state": "error", "label": "录音可能不完整，请核对已保存部分"}
        ai_busy = any(job["status"] in {"pending", "running", "retry_wait"} for job in review.jobs)
        review_jobs = self._snapshot_review_jobs(review.jobs)
        runtime_elapsed_ms = self._snapshot_elapsed_time(runtime, meeting)
        return {
            **self._snapshot_transcript_fields(meeting_id, meeting, page, snapshot_segments, semantic_paragraphs),
            **self._snapshot_discussion_fields(
                suggestion_rows, review, follow_up, coach_decision, runtime.realtime_provider_reservations,
                intelligence_timing,
            ),
            **self._snapshot_review_fields(review, review_jobs, runtime.import_job_row, review_documents, meeting),
            **self._snapshot_runtime_fields(
                runtime.audio_rows, audio_status, meeting, capture, recording_indicator, ai_busy,
                runtime_elapsed_ms, integrity,
            ),
        }

    def _snapshot_transcript_page_locked(self, meeting_id, segment_limit):
        last_seq = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM meeting_events WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()[0]
        )
        total_segments = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM transcript_segments WHERE meeting_id = ? AND duplicate_of_segment_id IS NULL",
                (meeting_id,),
            ).fetchone()[0]
        )
        source_duplicate_count = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM transcript_segments WHERE meeting_id = ? "
                "AND duplicate_of_segment_id IS NOT NULL",
                (meeting_id,),
            ).fetchone()[0]
        )
        segment_rows = list(
            reversed(
                self._conn.execute(
                    "SELECT * FROM transcript_segments WHERE meeting_id = ? "
                    "AND duplicate_of_segment_id IS NULL ORDER BY transcript_seq DESC LIMIT ?",
                    (meeting_id, segment_limit),
                ).fetchall()
            )
        )
        return _SnapshotTranscriptPage(last_seq, total_segments, source_duplicate_count, segment_rows)

    def _snapshot_paragraph_and_suggestion_rows_locked(self, meeting_id):
        paragraph_rows = self._conn.execute(
            "SELECT * FROM semantic_paragraphs WHERE meeting_id = ? ORDER BY start_ms, paragraph_id",
            (meeting_id,),
        ).fetchall()
        paragraph_checkpoint_rows = self._conn.execute(
            "SELECT paragraph_id, checkpoint_id FROM semantic_paragraph_checkpoints "
            "WHERE meeting_id = ? ORDER BY paragraph_id, ordinal",
            (meeting_id,),
        ).fetchall()
        suggestion_rows = self._conn.execute(
            "SELECT * FROM suggestions WHERE meeting_id = ? "
            "ORDER BY evidence_transcript_seq, created_at_ms, suggestion_id",
            (meeting_id,),
        ).fetchall()
        return paragraph_rows, paragraph_checkpoint_rows, suggestion_rows

    def _snapshot_meeting_and_review_locked(self, meeting_id):
        meeting_row = self._conn.execute(
            "SELECT * FROM meetings WHERE id = ?",
            (meeting_id,),
        ).fetchone()
        state = self._meeting_state_locked(meeting_id)
        discussion_row = self._current_discussion_locked(meeting_id)
        discussion = self._agent_work_item_dict(discussion_row) if discussion_row is not None else None
        jobs = self.list_jobs(meeting_id=meeting_id)
        minutes = self._minutes_locked(meeting_id)
        approach_row = self._conn.execute(
            "SELECT * FROM approach_artifacts WHERE meeting_id = ?",
            (meeting_id,),
        ).fetchone()
        review_document_rows = self._conn.execute(
            "SELECT * FROM review_documents WHERE meeting_id = ? "
            "AND document_kind IN ('minutes', 'decisions', 'action_items', 'risks', 'transcript') "
            "ORDER BY document_kind",
            (meeting_id,),
        ).fetchall()
        return _SnapshotReviewRows(meeting_row, state, discussion, jobs, minutes, approach_row, review_document_rows)

    def _snapshot_runtime_rows_locked(self, meeting_id, snapshot_now_ms):
        intelligence_event = self._conn.execute(
            "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
            "AND type = 'meeting.intelligence.applied' ORDER BY seq DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        audio_rows = self._conn.execute(
            "SELECT * FROM audio_chunks WHERE meeting_id = ? ORDER BY track, epoch, chunk_seq",
            (meeting_id,),
        ).fetchall()
        recording_rows = self._conn.execute(
            "SELECT * FROM recording_sessions WHERE meeting_id = ? ORDER BY track, epoch",
            (meeting_id,),
        ).fetchall()
        import_job_row = self._conn.execute(
            "SELECT * FROM recording_import_jobs WHERE meeting_id = ?",
            (meeting_id,),
        ).fetchone()
        realtime_provider_reservations = {
            reservation_id: self._public_realtime_provider_reservation(
                payload,
                now_ms=snapshot_now_ms,
            )
            for reservation_id, payload in self._realtime_provider_reservation_states_locked(
                meeting_id
            ).items()
        }
        return _SnapshotRuntimeRows(
            intelligence_event, audio_rows, recording_rows, import_job_row, realtime_provider_reservations,
        )

    def _snapshot_intelligence_projection(self, runtime: _SnapshotRuntimeRows):
        follow_up: dict[str, Any] | None = None
        intelligence_timing: dict[str, Any] | None = None
        coach_decision: dict[str, Any] | None = None
        if runtime.intelligence_event is not None:
            intelligence_payload = json.loads(runtime.intelligence_event["payload_json"] or "{}")
            raw_follow_up = intelligence_payload.get("follow_up")
            if isinstance(raw_follow_up, Mapping):
                follow_up = dict(raw_follow_up)
            raw_timing = intelligence_payload.get("timing")
            if isinstance(raw_timing, Mapping):
                intelligence_timing = dict(raw_timing)
            raw_decision = intelligence_payload.get("coach_decision")
            if isinstance(raw_decision, Mapping):
                coach_decision = dict(raw_decision)

        def project_provider_reservation(value: Any) -> Any:
            if not isinstance(value, Mapping):
                return value
            embedded = value.get("provider_reservation")
            if not isinstance(embedded, Mapping):
                return dict(value)
            reservation_id = str(embedded.get("reservation_id") or "").strip()
            authoritative = runtime.realtime_provider_reservations.get(reservation_id)
            if authoritative is None:
                return dict(value)
            return {
                **dict(value),
                "provider_reservation": {
                    **dict(embedded),
                    **authoritative,
                },
            }

        coach_decision = project_provider_reservation(coach_decision)
        follow_up = project_provider_reservation(follow_up)
        return follow_up, intelligence_timing, coach_decision

    def _snapshot_paragraph_projection(self, paragraph_checkpoint_rows, paragraph_rows):
        paragraph_checkpoint_ids: dict[str, list[str]] = {}
        for mapping in paragraph_checkpoint_rows:
            paragraph_checkpoint_ids.setdefault(str(mapping["paragraph_id"]), []).append(str(mapping["checkpoint_id"]))
        semantic_paragraphs = [
            self._semantic_paragraph_dict(
                row,
                checkpoint_ids=paragraph_checkpoint_ids.get(str(row["paragraph_id"]), []),
            )
            for row in paragraph_rows
        ]
        return semantic_paragraphs

    def _snapshot_capture_status(self, runtime: _SnapshotRuntimeRows, meeting, snapshot_now_ms):
        recording_dicts = [self._recording_session_dict(row) for row in runtime.recording_rows]
        capture = _capture_freshness_summary(
            recording_dicts,
            meeting_state=str(meeting["state"] if meeting is not None else "unknown"),
            now_ms=snapshot_now_ms,
        )
        recording_statuses = {str(row["status"]) for row in runtime.recording_rows}
        # A failed export from an earlier capture remains inspectable, but
        # must not hide the fresh lease of a successfully resumed recording.
        if capture["state"] == "active":
            audio_status = "recording"
        elif any(recording_attempt_failed(row) for row in recording_dicts):
            audio_status = "partial_failure" if "ready" in recording_statuses else "failed"
        elif "active" in recording_statuses:
            audio_status = "unknown"
        elif any(recording_needs_assembly(row) for row in recording_dicts):
            audio_status = "assembling"
        elif "ready" in recording_statuses or (
            runtime.audio_rows and meeting is not None and meeting["state"] != "live"
        ):
            audio_status = "saved"
        elif runtime.audio_rows:
            audio_status = "recording"
        else:
            # A live meeting is created before the capture transport starts.
            # Without an active session or durable audio chunk, report that
            # waiting state instead of claiming that recording is active.
            audio_status = "unknown"
        recording_indicator = (
            {"state": "error", "label": "部分录音未成功，已保存部分可回放"}
            if audio_status == "partial_failure"
            else
            {"state": "error", "label": "录音整理失败"}
            if audio_status == "failed"
            else {"state": "paused", "label": "录音待恢复"}
            if capture["state"] == "recoverable"
            else {"state": "active", "label": "正在录音"}
            if audio_status == "recording"
            else {"state": "busy", "label": "正在整理录音"}
            if audio_status == "assembling"
            else {"state": "idle", "label": "录音已保存"}
            if audio_status == "saved"
            else {"state": "unknown", "label": "等待录音"}
        )
        return capture, audio_status, recording_indicator

    def _snapshot_review_jobs(self, jobs):
        review_jobs: dict[str, dict[str, Any]] = {}
        for job in jobs:
            kind = str(job["kind"])
            if kind not in {"minutes", "approach", "index"}:
                continue
            current = review_jobs.get(kind)
            if current is not None and int(current["created_at_ms"]) > int(job["created_at_ms"]):
                continue
            review_jobs[kind] = {
                "id": job["id"],
                "kind": kind,
                "status": job["status"],
                "attempts": job["attempts"],
                "max_attempts": job["max_attempts"],
                "error_class": _public_job_error_class(job["error_class"]),
                "error_message": _public_job_error_message(job["error_class"]),
                "retryable": job["status"] in {"failed", "cancelled"} and not self.review_retry_blocked(job),
                "created_at_ms": job["created_at_ms"],
                "updated_at_ms": job["updated_at_ms"],
                "completed_at_ms": job["completed_at_ms"],
            }
            raw_output = job.get("output")
            if isinstance(raw_output, Mapping):
                safe_output = {key: raw_output[key] for key in ("degraded", "correction_degraded")
                               if type(raw_output.get(key)) is bool}
                reason = raw_output.get("correction_degraded_reason")
                if isinstance(reason, str) and reason in {
                    "correction_partial_coverage", "correction_jobs_missing", "correction_has_no_successful_job",
                    "correction_no_verified_segments",
                    "correction_wait_timeout", "correction_provider_not_configured",
                    "correction_provider_rates_not_configured", "correction_provider_budget_exhausted",
                    "v2_persistence_unavailable",
                }:
                    safe_output["correction_degraded_reason"] = reason
                if safe_output:
                    review_jobs[kind]["output"] = safe_output
        return review_jobs

    def _snapshot_elapsed_time(self, runtime: _SnapshotRuntimeRows, meeting):
        imported_recordings = [
            row for row in runtime.recording_rows if row["source_type"] == "imported_file"
        ]
        if runtime.import_job_row is not None or imported_recordings:
            # Upload/processing/retry timestamps are audit clocks, not the
            # duration of a prerecorded meeting. Do not invent a duration
            # before its normalized recording has been registered.
            ready_imports = [row for row in imported_recordings if row["status"] == "ready"]
            runtime_elapsed_ms = (
                sum(int(row["duration_ms"]) for row in ready_imports)
                if ready_imports
                else None
            )
        else:
            runtime_elapsed_ms = (
                max(
                    0,
                    int(
                        (meeting["ended_at_ms"] or meeting["updated_at_ms"])
                        - (meeting["started_at_ms"] or meeting["created_at_ms"])
                    ),
                )
                if meeting is not None
                else None
            )
        return runtime_elapsed_ms

    def _snapshot_transcript_fields(
        self, meeting_id, meeting, page: _SnapshotTranscriptPage, snapshot_segments, semantic_paragraphs,
    ):
        return {
            "meeting_id": meeting_id,
            "title": meeting["title"] if meeting is not None else None,
            "last_seq": page.last_seq,
            "segments": order_transcript_for_reading(snapshot_segments),
            "semantic_paragraphs": semantic_paragraphs,
            "active_paragraph": next(
                (paragraph for paragraph in semantic_paragraphs if paragraph["status"] == "active"),
                None,
            ),
            "transcript_page": {
                "returned": len(page.segment_rows),
                "total": page.total_segments,
                "source_duplicate_count": page.source_duplicate_count,
                "has_more": page.total_segments > len(page.segment_rows),
                "first_seq": int(page.segment_rows[0]["transcript_seq"]) if page.segment_rows else None,
                "last_seq": int(page.segment_rows[-1]["transcript_seq"]) if page.segment_rows else None,
            },
        }

    def _snapshot_discussion_fields(
        self, suggestion_rows, review: _SnapshotReviewRows, follow_up, coach_decision,
        realtime_provider_reservations, intelligence_timing,
    ):
        return {
            "suggestions": [self._suggestion_dict(row) for row in suggestion_rows],
            "jobs": [self._job_status_summary(job) for job in review.jobs],
            "current_topic": review.state["current_topic"],
            "discussion": review.discussion,
            "open_questions": review.state["open_questions"],
            "follow_up": follow_up,
            "coach_decision": coach_decision,
            "realtime_provider_reservations": realtime_provider_reservations,
            "intelligence_timing": intelligence_timing,
            "decision_candidates": review.state["decision_candidates"],
            "action_items": review.state["action_items"],
            "risks": review.state["risks"],
            "active_partial": None,
        }

    def _snapshot_review_fields(
        self, review: _SnapshotReviewRows, review_jobs, import_job_row, review_documents, meeting,
    ):
        return {
            "minutes": review.minutes,
            "approach_cards": json.loads(review.approach_row["cards_json"]) if review.approach_row is not None else [],
            "approach_artifact": {
                "job_id": review.approach_row["job_id"],
                "created_at_ms": int(review.approach_row["created_at_ms"]),
                "updated_at_ms": int(review.approach_row["updated_at_ms"]),
            } if review.approach_row is not None else None,
            "review_jobs": review_jobs,
            "import_job": self._import_job_dict(import_job_row) if import_job_row is not None else None,
            "documents": review_documents,
            **current_review_facts(review_documents),
            "review": {
                "status": (
                    "failed"
                    if any(job["status"] in {"failed", "cancelled"} for job in review_jobs.values())
                    else "processing"
                    if any(job["status"] in {"pending", "running", "retry_wait"} for job in review_jobs.values())
                    else "degraded"
                    if (review.minutes is not None and review.minutes["status"] == "degraded")
                    or (review.approach_row is not None and review.approach_row["degraded"])
                    else "ready"
                    if meeting is not None and meeting["state"] == "ended"
                    else "unavailable"
                ),
                "minutes_status": review.minutes["status"] if review.minutes is not None else None,
                "approach_status": ("degraded" if review.approach_row is not None and review.approach_row["degraded"] else "ready")
                if review.approach_row is not None
                else None,
                "indexed": any(job["kind"] == "index" and job["status"] == "succeeded" for job in review_jobs.values()),
            },
        }

    def _snapshot_runtime_fields(
        self, audio_rows, audio_status, meeting, capture, recording_indicator, ai_busy, runtime_elapsed_ms, integrity,
    ):
        return {
            "audio": {
                "chunk_count": len(audio_rows),
                "duration_ms": longest_track_duration_ms(audio_rows),
                "file_size_bytes": sum(int(row["file_size_bytes"]) for row in audio_rows),
                "tracks": sorted({str(row["track"]) for row in audio_rows}),
                "status": audio_status,
                **integrity,
            },
            "runtime": {
                "phase": meeting["state"] if meeting is not None else "unknown",
                "capture": capture,
                "recording": recording_indicator,
                "input": {"state": "unknown", "label": "等待输入状态"},
                "ai": {
                    "state": "busy" if ai_busy else "idle",
                    "label": "AI 正在处理" if ai_busy else "AI 已同步",
                    "error_class": None,
                },
                "elapsed_ms": runtime_elapsed_ms,
            },
        }
