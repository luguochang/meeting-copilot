from __future__ import annotations

import time
from typing import Any

from .project_meetings import restrict_history, visible_projects
from .projection_utils import _capture_freshness_summary
from .validation import _required


# Correlated predicates preserve pagination and filtering before LIMIT. A later
# successful assembly must not hide a gap reported by a previous connection.
_CAPTURE_GAP = (
    "EXISTS(SELECT 1 FROM meeting_events e WHERE e.meeting_id=m.id "
    "AND e.type IN ('recording.sealed','recording.interrupted','recording.failed') "
    "AND json_array_length(e.payload_json, '$.capture_receipt.gaps')>0)"
)
_ONLY_RECORDING = (
    "(m.state!='live' AND EXISTS(SELECT 1 FROM recording_sessions s "
    "WHERE s.meeting_id=m.id AND s.status='ready') "
    "AND NOT EXISTS(SELECT 1 FROM transcript_segments t WHERE t.meeting_id=m.id AND t.duplicate_of_segment_id IS NULL) "
    "AND NOT EXISTS(SELECT 1 FROM review_documents d WHERE d.meeting_id=m.id "
    "AND d.document_kind='transcript' AND d.user_modified=1) "
    "AND NOT EXISTS(SELECT 1 FROM minutes n WHERE n.meeting_id=m.id))"
)


def _history_audio(row, sessions):
    if row["has_capture_gap"]:
        return {"audio_status": "partial_failure"}
    statuses = {s["status"] for s in sessions}
    if "failed" in statuses:
        return {"audio_status": "partial_failure" if "ready" in statuses else "failed"}
    if statuses == {"ready"}:
        return {"audio_status": "saved"}
    return {}


class MeetingHistoryMixin:

    def list_meetings_page(
        self,
        *,
        limit: int = 100,
        query: str = "",
        status: str = "all",
        project_id: str | None = None,
        before_updated_at_ms: int | None = None,
        before_meeting_id: str | None = None,
        now_ms: int | None = None,
    ) -> dict[str, Any]:
        limit = int(limit)
        if not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500")
        normalized_query = " ".join(str(query or "").split())
        normalized_status = str(status or "all").strip().lower()
        history_now_ms = time.time_ns() // 1_000_000 if now_ms is None else max(0, int(now_ms))
        if normalized_status not in {"all", "live", "processing", "ready", "failed"}:
            raise ValueError("status must be all, live, processing, ready, or failed")
        where, parameters = self._meeting_history_filter(
            normalized_query, normalized_status, before_updated_at_ms, before_meeting_id,
        )
        where, parameters = restrict_history(where, parameters, project_id)
        with self._lock:
            rows, visible, job_rows, import_job_rows, recording_rows = self._meeting_history_rows_locked(
                where, parameters, limit,
            )
            projects = visible_projects(self._conn, visible, project_id)
        meetings = self._project_meeting_history(job_rows, import_job_rows, recording_rows, history_now_ms, visible)
        for meeting in meetings:
            meeting.update(projects.get(meeting["id"], {}))
        last = visible[-1] if visible else None
        return {
            "meetings": meetings,
            "has_more": len(rows) > limit,
            "next_cursor": (
                {
                    "before_updated_at_ms": int(last["updated_at_ms"]),
                    "before_meeting_id": str(last["id"]),
                }
                if last is not None and len(rows) > limit
                else None
            ),
        }

    def _meeting_history_filter(self, normalized_query, normalized_status, before_updated_at_ms, before_meeting_id):
        clauses: list[str] = []
        parameters: list[Any] = []
        if normalized_query:
            escaped = normalized_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            clauses.append("m.title LIKE ? ESCAPE '\\'")
            parameters.append(f"%{escaped}%")
        active_review = (
            "EXISTS(SELECT 1 FROM jobs j WHERE j.meeting_id = m.id "
            "AND j.kind IN ('minutes', 'approach', 'index') "
            "AND j.status IN ('pending', 'running', 'retry_wait'))"
        )
        failed_review = (
            "EXISTS(SELECT 1 FROM jobs j WHERE j.meeting_id = m.id "
            "AND j.kind IN ('minutes', 'approach', 'index') "
            "AND j.status IN ('failed', 'cancelled'))"
        )
        active_import = (
            "EXISTS(SELECT 1 FROM recording_import_jobs i WHERE i.meeting_id = m.id "
            "AND i.status IN ('pending', 'running', 'retry_wait'))"
        )
        failed_import = (
            "EXISTS(SELECT 1 FROM recording_import_jobs i WHERE i.meeting_id = m.id "
            "AND i.status IN ('failed', 'cancelled'))"
        )
        active_review = f"({active_review} AND NOT {_ONLY_RECORDING} AND NOT {_CAPTURE_GAP})"
        failed_review = f"(({failed_review} AND NOT {_ONLY_RECORDING}) OR (m.state!='live' AND {_CAPTURE_GAP}))"
        if normalized_status == "live":
            clauses.append("m.state = 'live'")
        elif normalized_status == "processing":
            clauses.append(f"({active_review} OR {active_import})")
        elif normalized_status == "failed":
            clauses.append(f"({failed_review} OR {failed_import})")
        elif normalized_status == "ready":
            clauses.append("m.state != 'live'")
            clauses.append(f"NOT ({active_review})")
            clauses.append(f"NOT ({failed_review})")
            clauses.append(f"NOT ({active_import})")
            clauses.append(f"NOT ({failed_import})")
        if before_updated_at_ms is not None or before_meeting_id is not None:
            if before_updated_at_ms is None or not str(before_meeting_id or "").strip():
                raise ValueError("history cursor requires both timestamp and meeting id")
            clauses.append("(m.updated_at_ms < ? OR (m.updated_at_ms = ? AND m.id < ?))")
            parameters.extend(
                [
                    max(0, int(before_updated_at_ms)),
                    max(0, int(before_updated_at_ms)),
                    _required(str(before_meeting_id), "before_meeting_id"),
                ]
            )
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, parameters

    def _meeting_history_rows_locked(self, where, parameters, limit):
        rows = self._conn.execute(
            "SELECT m.*, "
            f"{_CAPTURE_GAP} AS has_capture_gap, "
            "(SELECT COUNT(*) FROM transcript_segments t WHERE t.meeting_id = m.id "
            "AND t.duplicate_of_segment_id IS NULL) "
            "AS segment_count, "
            "(SELECT COUNT(*) FROM suggestions s WHERE s.meeting_id = m.id "
            "AND s.status = 'committed') AS suggestion_count, "
            "COALESCE((SELECT SUM(a.duration_ms) FROM audio_chunks a "
            "WHERE a.meeting_id = m.id GROUP BY a.track "
            "ORDER BY SUM(a.duration_ms) DESC LIMIT 1), 0) AS audio_duration_ms, "
            "EXISTS(SELECT 1 FROM minutes n WHERE n.meeting_id = m.id) AS has_minutes "
            f"FROM meetings m {where} ORDER BY m.updated_at_ms DESC, m.id DESC LIMIT ?",
            (*parameters, limit + 1),
        ).fetchall()
        visible = rows[:limit]
        meeting_ids = [str(row["id"]) for row in visible]
        job_rows = (
            self._conn.execute(
                "SELECT * FROM jobs WHERE kind IN ('minutes', 'approach', 'index') "
                f"AND meeting_id IN ({','.join('?' for _ in meeting_ids)}) "
                "ORDER BY meeting_id, kind, created_at_ms DESC, rowid DESC",
                meeting_ids,
            ).fetchall()
            if meeting_ids
            else []
        )
        import_job_rows = (
            self._conn.execute(
                "SELECT * FROM recording_import_jobs "
                f"WHERE meeting_id IN ({','.join('?' for _ in meeting_ids)}) "
                "ORDER BY meeting_id",
                meeting_ids,
            ).fetchall()
            if meeting_ids
            else []
        )
        recording_rows = (
            self._conn.execute(
                "SELECT meeting_id, track, status, lease_until_ms, updated_at_ms "
                "FROM recording_sessions "
                f"WHERE meeting_id IN ({','.join('?' for _ in meeting_ids)}) "
                "ORDER BY meeting_id, track, epoch",
                meeting_ids,
            ).fetchall()
            if meeting_ids
            else []
        )
        return rows, visible, job_rows, import_job_rows, recording_rows

    def _project_meeting_history(self, job_rows, import_job_rows, recording_rows, history_now_ms, visible):
        review_jobs: dict[str, dict[str, dict[str, Any]]] = {}
        for job_row in job_rows:
            meeting_jobs = review_jobs.setdefault(str(job_row["meeting_id"]), {})
            kind = str(job_row["kind"])
            if kind not in meeting_jobs:
                meeting_jobs[kind] = self._job_status_summary(self._job_dict(job_row))
        import_jobs = {
            str(import_job_row["meeting_id"]): self._import_job_dict(import_job_row)
            for import_job_row in import_job_rows
        }
        recordings_by_meeting: dict[str, list[dict[str, Any]]] = {}
        for recording_row in recording_rows:
            recordings_by_meeting.setdefault(str(recording_row["meeting_id"]), []).append(dict(recording_row))
        meetings = [
            {
                **self._meeting_dict(row),
                **_history_audio(row, recordings_by_meeting.get(str(row["id"]), [])),
                "segment_count": int(row["segment_count"]),
                "suggestion_count": int(row["suggestion_count"]),
                "audio_duration_ms": int(row["audio_duration_ms"]),
                "has_minutes": bool(row["has_minutes"]),
                "review_jobs": review_jobs.get(str(row["id"]), {}),
                "capture": _capture_freshness_summary(
                    recordings_by_meeting.get(str(row["id"]), []),
                    meeting_state=str(row["state"]),
                    now_ms=history_now_ms,
                ),
                **({"import_job": import_jobs[str(row["id"])]} if str(row["id"]) in import_jobs else {}),
            }
            for row in visible
        ]
        return meetings

    def list_meetings(self, *, limit: int = 100) -> list[dict[str, Any]]:
        return self.list_meetings_page(limit=limit)["meetings"]
