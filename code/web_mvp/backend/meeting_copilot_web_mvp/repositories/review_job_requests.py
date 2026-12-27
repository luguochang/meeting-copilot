from __future__ import annotations

from typing import Any

from .constants import REVIEW_JOB_DEADLINE_MS, REVIEW_JOB_KINDS
from .projection_utils import _stable_id
from .validation import _required


class ReviewJobRequestsMixin:

    def review_retry_blocked(self, job, source=None) -> bool:
        if job["status"] != "failed" or job["error_class"] != "post_meeting_source_ineligible":
            return False
        with self._lock:
            meeting_id = job["meeting_id"]
            source = source or self._canonical_transcript_state_locked(meeting_id)
            if not source["segments"] or source["hash"] == job["evidence_hash"]:
                return True
            # Legacy automatic jobs recorded the last segment hash only.
            latest = source["latest"]
            if source["authored"] or latest is None or latest["evidence_hash"] != job["evidence_hash"]:
                return False
            changed = self._conn.execute(
                "SELECT 1 FROM transcript_segments WHERE meeting_id=? AND updated_at_ms>? LIMIT 1",
                (meeting_id, job["created_at_ms"]),
            ).fetchone()
            return changed is None

    def enqueue_review_job(
        self,
        *,
        meeting_id: str,
        kind: str,
        now_ms: int,
        max_attempts: int = 3,
        observed_job_id: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        kind = _required(kind, "kind").lower()
        if kind not in REVIEW_JOB_KINDS:
            raise ValueError(f"kind must be one of {sorted(REVIEW_JOB_KINDS)}")
        now_ms = max(0, int(now_ms))
        max_attempts = int(max_attempts)
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            transcript = self._canonical_transcript_state_locked(meeting_id)
            latest = transcript["latest"]
            current = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id=? AND kind=? ORDER BY created_at_ms DESC, rowid DESC LIMIT 1",
                (meeting_id, kind),
            ).fetchone()
            if current is not None and self.review_retry_blocked(current, transcript):
                raise ValueError("post_meeting_source_ineligible")
            if latest is None:
                raise ValueError("review job requires at least one transcript segment")
            if not transcript["segments"] and kind != "index":
                raise ValueError("post_meeting_source_ineligible")
            if current is not None and observed_job_id is not None and observed_job_id != current["id"]:
                return {"created": False, "job": self._job_dict(current)}
            # Pending legacy end jobs used the final segment hash. Like new jobs they
            # capture the current whole transcript when their handler starts.
            if current is not None and current["status"] in {"pending", "retry_wait"}:
                return {"created": False, "job": self._job_dict(current)}
            if current is not None and current["status"] == "running" and current["generation_id"] is None and not transcript["authored"]:
                changed_since_claim = self._conn.execute(
                    "SELECT 1 FROM transcript_segments WHERE meeting_id=? AND updated_at_ms>? LIMIT 1",
                    (meeting_id, current["job_started_at_ms"] or current["created_at_ms"]),
                ).fetchone()
                if changed_since_claim is None:
                    return {"created": False, "job": self._job_dict(current)}
            active = self._conn.execute(
                "SELECT * FROM jobs WHERE meeting_id = ? AND kind = ? AND input_version = ? "
                "AND evidence_hash = ? AND status IN ('pending', 'running', 'retry_wait') "
                "ORDER BY created_at_ms DESC, id DESC LIMIT 1",
                (meeting_id, kind, transcript["revision"], transcript["hash"]),
            ).fetchone()
            if active is not None:
                return {"created": False, "job": self._job_dict(active)}
            row = self._insert_manual_review_job_locked(meeting_id, kind, max_attempts, latest, transcript, now_ms)
        return {"created": True, "job": self._job_dict(row)}

    def _insert_manual_review_job_locked(self, meeting_id, kind, max_attempts, latest, transcript, now_ms):
        generation = int(
            self._conn.execute(
                "SELECT COUNT(*) + 1 FROM jobs WHERE meeting_id = ? AND kind = ?",
                (meeting_id, kind),
            ).fetchone()[0]
        )
        job_id = _stable_id("job", meeting_id, kind, "manual", str(generation))
        self._conn.execute(
            "INSERT INTO jobs (id, meeting_id, kind, status, priority, input_transcript_seq, "
            "input_version, evidence_segment_id, evidence_hash, generation_id, idempotency_key, "
            "attempts, max_attempts, next_attempt_at_ms, deadline_at_ms, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)",
            (
                job_id,
                meeting_id,
                kind,
                {"minutes": 60, "approach": 50, "index": 40}[kind],
                int(latest["transcript_seq"]),
                int(transcript["revision"]),
                str(latest["segment_id"]),
                str(transcript["hash"]),
                f"review:{kind}:{generation}",
                f"review.retry:{meeting_id}:{kind}:{generation}",
                max_attempts,
                now_ms,
                now_ms + REVIEW_JOB_DEADLINE_MS,
                now_ms,
                now_ms,
            ),
        )
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type="meeting.review_job.retry_requested",
            aggregate_type="job",
            aggregate_id=job_id,
            occurred_at_ms=now_ms,
            idempotency_key=f"meeting.review_job.retry_requested:{job_id}",
            payload={"job_id": job_id, "kind": kind, "input_version": transcript["revision"]},
            correlation_id=meeting_id,
        )
        row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return row

    def enqueue_transcript_correction_retry(
        self,
        *,
        meeting_id: str,
        now_ms: int,
        max_attempts: int = 3,
    ) -> dict[str, Any]:
        """Queue a bounded retry for every transcript segment without a usable correction.

        Realtime correction jobs are created per final segment, but the normal
        live path can exhaust its Provider/billing gates before any request is
        made.  A post-meeting retry must therefore reset only failed/pending
        segments and create fresh durable rows; historical failed rows remain
        intact for audit and are never mutated into a false success.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        max_attempts = int(max_attempts)
        if max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            meeting = self._conn.execute(
                "SELECT state FROM meetings WHERE id = ?", (meeting_id,)
            ).fetchone()
            if meeting is None:
                raise KeyError(f"meeting not found: {meeting_id}")

            active = self._active_correction_retry_locked(meeting_id)
            if active is not None:
                return {
                    "created": False,
                    "reason": "in_flight",
                    "jobs": [self._job_dict(active)],
                    "segment_count": 0,
                }

            rows = self._retryable_correction_segments_locked(meeting_id)
            if not rows:
                return {
                    "created": False,
                    "reason": "no_retryable_segments",
                    "jobs": [],
                    "segment_count": 0,
                }

            generation, jobs = self._create_segment_correction_jobs_locked(meeting_id, rows, now_ms, max_attempts)

            self._publish_correction_retry_request_locked(meeting_id, now_ms, generation, jobs)
        return {
            "created": True,
            "reason": "queued",
            "jobs": jobs,
            "segment_count": len(jobs),
        }

    def _create_segment_correction_jobs_locked(self, meeting_id, rows, now_ms, max_attempts):
        generation = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM jobs WHERE meeting_id = ? AND kind = 'correction'",
                (meeting_id,),
            ).fetchone()[0]
        ) + 1
        jobs: list[dict[str, Any]] = []
        for offset, row in enumerate(rows):
            segment_id = str(row["segment_id"])
            self._conn.execute(
                "UPDATE transcript_segments SET correction_status = 'pending', "
                "correction_error_class = NULL, correction_updated_at_ms = ?, updated_at_ms = ? "
                "WHERE meeting_id = ? AND segment_id = ? AND revision = 1",
                (now_ms, now_ms, meeting_id, segment_id),
            )
            job_id = _stable_id(
                "job", meeting_id, "correction", "manual_retry", str(generation), str(offset)
            )
            idempotency_key = f"correction.retry:{meeting_id}:{generation}:{offset}"
            self._conn.execute(
                "INSERT INTO jobs ("
                "id, meeting_id, kind, status, priority, input_transcript_seq, input_version, "
                "evidence_segment_id, evidence_hash, generation_id, idempotency_key, attempts, "
                "max_attempts, next_attempt_at_ms, deadline_at_ms, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, 'correction', 'pending', 120, ?, ?, ?, ?, ?, ?, 0, ?, ?, NULL, ?, ?)",
                (
                    job_id,
                    meeting_id,
                    int(row["transcript_seq"]),
                    int(row["revision"]),
                    segment_id,
                    str(row["evidence_hash"]),
                    f"correction:{meeting_id}:manual_retry:{generation}:{offset}",
                    idempotency_key,
                    max_attempts,
                    now_ms,
                    now_ms,
                    now_ms,
                ),
            )
            job = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            jobs.append(self._job_dict(job))
        return generation, jobs

    def _active_correction_retry_locked(self, meeting_id):
        active = self._conn.execute(
            "SELECT * FROM jobs WHERE meeting_id = ? AND kind = 'correction' "
            "AND status IN ('pending', 'running', 'retry_wait') "
            "ORDER BY created_at_ms DESC, id DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        return active

    def _retryable_correction_segments_locked(self, meeting_id):
        rows = self._conn.execute(
            "SELECT * FROM transcript_segments WHERE meeting_id = ? "
            "AND duplicate_of_segment_id IS NULL "
            "AND correction_status IN ('failed_preserved_original', 'pending', 'processing') "
            "ORDER BY transcript_seq",
            (meeting_id,),
        ).fetchall()
        return rows

    def _publish_correction_retry_request_locked(self, meeting_id, now_ms, generation, jobs):
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type="meeting.transcript_correction.retry_requested",
            aggregate_type="transcript_correction",
            aggregate_id=meeting_id,
            occurred_at_ms=now_ms,
            idempotency_key=f"meeting.transcript_correction.retry_requested:{meeting_id}:{generation}",
            payload={
                "meeting_id": meeting_id,
                "generation": generation,
                "segment_count": len(jobs),
            },
            correlation_id=meeting_id,
        )
