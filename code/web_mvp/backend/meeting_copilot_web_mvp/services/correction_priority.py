from __future__ import annotations

import time
from typing import Any, Mapping

from meeting_copilot_web_mvp.automatic_coach_policy import is_automatic_participation_discussion
from meeting_copilot_web_mvp.v2_persistence import INTELLIGENCE_REALTIME_BUDGET_MS

from .app_constants import REALTIME_CORRECTION_MAX_PRIORITY_WAIT_MS
from .correction_audit import CorrectionProviderPriorityDeferred


class CorrectionPriorityMixin:
    def _open_realtime_jobs_for_correction(self,
        meeting_id: str,
        *,
        now_ms: int,
    ) -> list[dict[str, Any]]:
        """Return Answer/Pi jobs that still own the initial realtime window.

        Correction and intelligence have independent durable consumers. The
        correction worker therefore needs an explicit admission barrier before
        it starts a Provider request; otherwise a slow correction can consume
        the shared upstream budget while Pi is still waiting for its first
        token. Running intelligence is always a blocker until its handler
        settles. Pending/retry-wait intelligence only blocks while its durable
        deadline is still viable. Meeting-end correction bypasses this helper
        because ``end_meeting`` cancels pending Pi work and creates the final
        correction job that must be allowed to finish.
        """

        if self.v2_persistence is None:
            return []
        normalized_now_ms = max(0, int(now_ms))
        blockers: list[dict[str, Any]] = []
        for lane in ("answer", "intelligence"):
            for candidate in self.v2_persistence.list_jobs(
                meeting_id=str(meeting_id),
                lane=lane,
            ):
                if (candidate.get("request_context") or {}).get("task_mode") == "discussion_state":
                    continue
                status = str(candidate.get("status") or "")
                if is_automatic_participation_discussion(candidate):
                    try:
                        attempts = self.pipeline_traces.get(str(candidate["id"])).execution_snapshot()["provider_attempts"]
                    except (KeyError, ValueError):
                        attempts = None
                    if attempts == [] or (attempts is None and status in {"pending", "retry_wait"}):
                        # An automatic run that has not dispatched yields to
                        # its prerequisite L2. Real in-flight/manual work keeps priority.
                        continue
                if status != "running" and self._profile_disables_automatic_job(candidate):
                    continue
                if status == "running":
                    blockers.append(candidate)
                    continue
                if status not in {"pending", "retry_wait"}:
                    continue
                if lane == "answer":
                    blockers.append(candidate)
                    continue
                deadline_at_ms = candidate.get("deadline_at_ms")
                if deadline_at_ms is None:
                    # Rows from before the deadline column was introduced are
                    # backfilled by ``claim_next_job``. Use the same derivation
                    # here so an old, never-claimed row cannot block correction
                    # forever when the intelligence worker is not running.
                    deadline_at_ms = int(candidate.get("created_at_ms") or 0) + INTELLIGENCE_REALTIME_BUDGET_MS
                if int(deadline_at_ms) > normalized_now_ms:
                    blockers.append(candidate)
        return blockers

    def _defer_correction_for_realtime_priority(self, job: Mapping[str, Any]) -> None:
        """Raise a retryable priority defer before any correction Provider call."""

        meeting_id = str(job.get("meeting_id") or "").strip()
        if not meeting_id:
            return
        now_ms = time.time_ns() // 1_000_000
        created_at_ms = max(0, int(job.get("created_at_ms") or now_ms))
        if now_ms - created_at_ms >= REALTIME_CORRECTION_MAX_PRIORITY_WAIT_MS:
            return
        if str(job.get("idempotency_key") or "").endswith("meeting.ended"):
            return
        if self.v2_persistence is not None:
            try:
                if self.v2_persistence.get_meeting(meeting_id).get("state") == "ended":
                    return
            except KeyError:
                # Let the normal correction path report a missing meeting.
                pass
        blockers = self._open_realtime_jobs_for_correction(
            meeting_id,
            now_ms=now_ms,
        )
        if blockers:
            raise CorrectionProviderPriorityDeferred(blocking_job_ids=[str(candidate["id"]) for candidate in blockers])
