from __future__ import annotations

from .constants import INTELLIGENCE_MAX_BATCH_SEGMENTS, INTELLIGENCE_REALTIME_BUDGET_MS
from .intelligence_context import intelligence_deadline_at_ms, intelligence_next_attempt_at_ms
from .projection_utils import _stable_id


class TranscriptFinalJobMixin:
    def _coalescible_transcript_job_locked(self, final, transcript_seq):
        # Older databases may have intelligence rows created before
        # absolute deadlines were introduced. Backfill those rows
        # from their original creation time before deciding whether
        # a new final can coalesce into them.
        self._conn.execute(
            "UPDATE jobs SET deadline_at_ms = created_at_ms + ? "
            "WHERE meeting_id = ? AND kind = 'intelligence' "
            "AND deadline_at_ms IS NULL",
            (INTELLIGENCE_REALTIME_BUDGET_MS, final.meeting_id),
        )
        recent_jobs = self._conn.execute(
            "SELECT id, status, input_transcript_seq, deadline_at_ms, created_at_ms FROM jobs "
            "WHERE meeting_id = ? AND kind = 'intelligence' "
            "AND trigger_type IN ('delta', 'transcript_delta') "
            "ORDER BY input_transcript_seq DESC, created_at_ms DESC, id DESC LIMIT 2",
            (final.meeting_id,),
        ).fetchall()
        latest_job = recent_jobs[0] if recent_jobs else None
        previous_batch_end = (
            int(recent_jobs[1]["input_transcript_seq"] or 0)
            if len(recent_jobs) > 1
            else 0
        )
        latest_has_applied_event = (
            latest_job is not None
            and self._conn.execute(
                "SELECT 1 FROM meeting_events WHERE meeting_id = ? "
                "AND idempotency_key = ? LIMIT 1",
                (final.meeting_id, f"meeting.intelligence.applied:{latest_job['id']}"),
            ).fetchone()
            is not None
        )
        coalescible_job = (
            latest_job
            if latest_job is not None
            and not latest_has_applied_event
            and str(latest_job["status"]) in {"pending", "retry_wait"}
            and latest_job["deadline_at_ms"] is not None
            and int(latest_job["deadline_at_ms"]) > final.now_ms
            and transcript_seq - previous_batch_end <= INTELLIGENCE_MAX_BATCH_SEGMENTS
            else None
        )
        return coalescible_job

    def _plan_llm_first_final_jobs_locked(
        self, paragraph_projection, final, transcript_seq, job_specs, ids,
    ):
        if paragraph_projection is None:
            raise RuntimeError("LLM-first intelligence requires a semantic paragraph")
        paragraph_id = str(paragraph_projection["paragraph_id"])
        paragraph_revision = int(paragraph_projection["revision"])
        coalescible_job = self._coalescible_transcript_job_locked(final, transcript_seq)
        intelligence_job_id = (
            str(coalescible_job["id"])
            if coalescible_job is not None
            else _stable_id(
                "job",
                final.meeting_id,
                paragraph_id,
                str(paragraph_revision),
                # A settled intelligence job must never absorb a
                # later final just because the semantic paragraph
                # revision is unchanged. Reuse the prior ID only
                # for an actually coalescible pending job above;
                # once it has settled, final_id makes the new
                # durable turn independently addressable.
                final.final_id,
                "intelligence",
            )
        )
        job_specs.append(
            (
                "intelligence",
                intelligence_job_id,
                120,
                f"intelligence:{final.meeting_id}:{paragraph_id}:{paragraph_revision}",
                paragraph_revision,
            )
        )
        if final.should_enqueue_answer:
            job_specs.append(
                (
                    "answer",
                    ids.answer_job_id,
                    140,
                    ids.answer_generation_id,
                    transcript_seq,
                )
            )
        # Keep realtime intelligence ahead of live correction in
        # the durable metadata as well as at handler admission.
        # The executor currently claims lanes independently, so
        # the app-level priority gate remains authoritative.
        job_specs.append(("correction", ids.correction_job_id, 80, None, transcript_seq))
        return coalescible_job, intelligence_job_id

    def _final_job_schedule(self, final, kind, coalescible_job):
        deadline_at_ms = (
            intelligence_deadline_at_ms(final.now_ms)
            if kind == "intelligence"
            else None
        )
        existing_deadline_at_ms: int | None = None
        if kind == "intelligence" and coalescible_job is not None:
            existing_deadline_at_ms = (
                int(coalescible_job["deadline_at_ms"])
                if coalescible_job["deadline_at_ms"] is not None
                else intelligence_deadline_at_ms(int(coalescible_job["created_at_ms"]))
            )
        effective_deadline_at_ms = (
            existing_deadline_at_ms
            if existing_deadline_at_ms is not None
            else deadline_at_ms
        )
        next_attempt_at_ms = (
            intelligence_next_attempt_at_ms(
                now_ms=final.now_ms,
                deadline_at_ms=int(effective_deadline_at_ms),
                debounce_ms=self.intelligence_debounce_ms,
            )
            if kind == "intelligence"
            else final.now_ms
        )
        return deadline_at_ms, effective_deadline_at_ms, next_attempt_at_ms

    def _insert_derived_final_job_locked(
        self, job_id, final, kind, priority, transcript_seq, input_version, job_generation_id,
        next_attempt_at_ms, deadline_at_ms,
    ):
        self._conn.execute(
            "INSERT OR IGNORE INTO jobs ("
            "id, meeting_id, kind, status, priority, input_transcript_seq, "
            "input_version, evidence_segment_id, evidence_hash, generation_id, "
            "idempotency_key, attempts, max_attempts, next_attempt_at_ms, "
            "deadline_at_ms, final_committed_at_ms, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?)",
            (
                job_id,
                final.meeting_id,
                kind,
                priority,
                transcript_seq,
                input_version,
                final.segment_id,
                final.evidence_hash,
                job_generation_id,
                f"{kind}:{final.meeting_id}:{final.final_id}",
                final.max_attempts,
                next_attempt_at_ms,
                deadline_at_ms,
                final.now_ms if kind == "intelligence" else None,
                final.now_ms,
                final.now_ms,
            ),
        )

    def _update_pending_final_intelligence_locked(
        self, transcript_seq, input_version, final, job_generation_id, next_attempt_at_ms,
        effective_deadline_at_ms, job_id,
    ):
        self._conn.execute(
            "UPDATE jobs SET input_transcript_seq = ?, input_version = ?, "
            "evidence_segment_id = ?, evidence_hash = ?, generation_id = ?, "
            "next_attempt_at_ms = ?, deadline_at_ms = COALESCE(deadline_at_ms, ?), "
            "final_committed_at_ms = COALESCE(final_committed_at_ms, ?), "
            "job_started_at_ms = NULL, decision_completed_at_ms = NULL, "
            "projected_at_ms = NULL, updated_at_ms = ? "
            "WHERE id = ? AND status IN ('pending', 'retry_wait')",
            (
                transcript_seq,
                input_version,
                final.segment_id,
                final.evidence_hash,
                job_generation_id,
                next_attempt_at_ms,
                effective_deadline_at_ms,
                final.now_ms,
                final.now_ms,
                job_id,
            ),
        )

    def _enqueue_final_job_specs_locked(
        self, job_specs, final, coalescible_job, transcript_seq, created,
    ):
        for kind, job_id, priority, job_generation_id, input_version in job_specs:
            # The budget starts when ASR committed the first final for
            # this job. Coalescing later finals must never move it.
            deadline_at_ms, effective_deadline_at_ms, next_attempt_at_ms = self._final_job_schedule(
                final, kind, coalescible_job,
            )
            self._insert_derived_final_job_locked(
                job_id, final, kind, priority, transcript_seq, input_version, job_generation_id,
                next_attempt_at_ms, deadline_at_ms,
            )
            if kind == "answer" and created:
                self._conn.execute(
                    "UPDATE jobs SET trigger_type = ? WHERE id = ?",
                    (final.answer_trigger_type, job_id),
                )
            if kind == "intelligence":
                # A replay of an already committed final is idempotent:
                # it must not move the original evidence clock or wake
                # a job that the first commit already scheduled.
                if not created:
                    continue
                self._update_pending_final_intelligence_locked(
                    transcript_seq, input_version, final, job_generation_id, next_attempt_at_ms,
                    effective_deadline_at_ms, job_id,
                )

    def _enqueue_final_derivations_locked(
        self, final, intelligence_job_id, paragraph_projection, transcript_seq, ids, created,
    ):
        job_specs: list[tuple[str, str, int, str | None, int]] = []
        coalescible_job = None
        if self.semantic_projection_mode == "llm_first" and final.enqueue_intelligence:
            coalescible_job, intelligence_job_id = self._plan_llm_first_final_jobs_locked(
                paragraph_projection, final, transcript_seq, job_specs, ids,
            )
        elif self.semantic_projection_mode == "llm_first":
            # Participation schedules its semantic reads separately;
            # correction remains durable even with legacy analysis off.
            job_specs.append(("correction", ids.correction_job_id, 80, None, transcript_seq))
            if final.should_enqueue_answer:
                job_specs.append(("answer", ids.answer_job_id, 140, ids.answer_generation_id, transcript_seq))
        else:
            job_specs.extend(
                (
                    ("correction", ids.correction_job_id, 100, None, transcript_seq),
                )
            )
            if final.enqueue_intelligence:
                job_specs.append(("suggestion", ids.suggestion_job_id, 90, ids.generation_id, transcript_seq))
        self._enqueue_final_job_specs_locked(
            job_specs, final, coalescible_job, transcript_seq, created,
        )
        return intelligence_job_id
