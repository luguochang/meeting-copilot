from __future__ import annotations

import asyncio
import time
from typing import Any, Mapping

from .app_constants import REALTIME_COACH_RESERVATION_TTL_MS, _log
from .coach_lifecycle import _coach_episode_descriptors_for_reservation
from .intelligence_job_state import IntelligenceJobRun


class IntelligenceReservationMixin:
    def _ij_identify_reservation(self, run: IntelligenceJobRun) -> None:
        run.reservation.reservation_now_ms = time.time_ns() // 1_000_000
        run.reservation.reservation_id = f"realtime-provider:{run.job['id']}"
        run.reservation.reservation_episode_ids = [
            str(item.get("episode_id") or "").strip()
            for item in run.candidates.eligible_coach_candidate_payloads
            if str(item.get("episode_id") or "").strip()
        ]
        run.reservation.reservation_candidate_keys = [
            str(item.get("candidate_key") or "").strip()
            for item in run.candidates.eligible_coach_candidate_payloads
            if str(item.get("candidate_key") or "").strip()
        ]
        # An explicit user request is itself the durable discourse unit.
        # It intentionally has no lexical candidate event, but it still
        # needs the same cross-worker Provider reservation fence. Keep the
        # synthetic key scoped to this job and label it as a request so it
        # cannot be mistaken for host-detected evidence later.
        if (
            run.evidence.request.trigger_type in {"user_request", "task_due", "answer_ready", "discussion_update"}
            and not run.reservation.reservation_candidate_keys
        ):
            run.reservation.reservation_candidate_keys = [
                (
                    f"user-request:{run.evidence.meeting_id}:{run.job['id']}"
                    if run.evidence.request.trigger_type == "user_request"
                    else f"answer-ready:{run.evidence.meeting_id}:{run.evidence.request.work_item_id or run.job['id']}"
                    if run.evidence.request.trigger_type == "answer_ready"
                    else f"task-due:{run.evidence.meeting_id}:{run.evidence.request.work_item_id or run.job['id']}"
                )
            ]
        run.reservation.reservation_episode_descriptors = _coach_episode_descriptors_for_reservation(
            run.candidates.eligible_coach_candidate_payloads
        )
        run.reservation.reservation_priority = max(
            (int(item.get("candidate_priority") or 0) for item in run.candidates.eligible_coach_candidate_payloads),
            default=0,
        )

    def _ij_reserve_provider_attempt(self, run: IntelligenceJobRun) -> None:
        try:
            run.reservation.reservation_result = self.v2_persistence.reserve_realtime_provider_attempt(
                meeting_id=run.evidence.meeting_id,
                job_id=str(run.job["id"]),
                reservation_id=run.reservation.reservation_id,
                episode_ids=run.reservation.reservation_episode_ids,
                episode_descriptors=run.reservation.reservation_episode_descriptors,
                candidate_keys=run.reservation.reservation_candidate_keys,
                priority=run.reservation.reservation_priority,
                reserved_at_ms=run.reservation.reservation_now_ms,
                expires_at_ms=run.reservation.reservation_now_ms + REALTIME_COACH_RESERVATION_TTL_MS,
            )
        except Exception as exc:
            # Do not call a Provider when the safety reservation cannot be
            # written. The next durable worker pass can retry the job.
            run.admission.coach_reservation_suppressed = True
            run.admission.coach_reservation_reason = "realtime_provider_reservation_unavailable"
            _log.error(
                "meeting.v2.realtime_coach_reservation_failed",
                meeting_id=run.evidence.meeting_id,
                job_id=str(run.job["id"]),
                error_class=type(exc).__name__,
            )
            run.reservation.reservation_result = {
                "reserved": False,
                "reason": run.admission.coach_reservation_reason,
            }

    def _ij_apply_reservation_result(self, run: IntelligenceJobRun) -> None:
        if bool(run.reservation.reservation_result.get("reserved")):
            run.admission.coach_reservation = dict(run.reservation.reservation_result)
            run.admission.coach_reservation_audit = {
                "reservation_id": str(
                    run.reservation.reservation_result.get("reservation_id") or run.reservation.reservation_id
                ),
                "status": "reserved",
                "idempotent": bool(run.reservation.reservation_result.get("idempotent")),
                "priority": int(
                    run.reservation.reservation_result.get("priority") or run.reservation.reservation_priority
                ),
                "attempt_generation": run.reservation.reservation_result.get("attempt_generation"),
                "attempt_token": run.reservation.reservation_result.get("attempt_token"),
                "expires_at_ms": int(
                    run.reservation.reservation_result.get("expires_at_ms")
                    or run.reservation.reservation_now_ms + REALTIME_COACH_RESERVATION_TTL_MS
                ),
            }
        else:
            run.admission.coach_reservation_suppressed = True
            run.admission.coach_reservation_reason = str(
                run.reservation.reservation_result.get("reason") or "realtime_provider_episode_reserved"
            )
            raw_conflict = run.reservation.reservation_result.get("conflict")
            run.admission.coach_reservation_conflict = dict(raw_conflict) if isinstance(raw_conflict, Mapping) else None
            run.admission.coach_triggered = False
            if run.admission.coach_circuit_permit is not None:
                # No Provider work starts when an episode reservation loses
                # the race, so this admission cannot consume circuit state.
                run.admission.coach_circuit_permit.release()
                run.admission.coach_circuit_permit = None

    def _ij_reserve_coach_episode(self, run: IntelligenceJobRun) -> None:
        # The circuit only protects the Provider lane. A durable reservation
        # additionally protects the discourse episode while the Pi request is
        # in flight and across a worker restart before projection commits.
        if (
            run.admission.coach_triggered
            and run.policy.coach_runtime_requested == "pi"
            and self.v2_persistence is not None
        ):
            self._ij_identify_reservation(run)
            self._ij_reserve_provider_attempt(run)
            self._ij_apply_reservation_result(run)

    def _ij_record_finished_reservation(
        self,
        run: IntelligenceJobRun,
        finished,
        status,
        reason,
        reservation_id,
    ) -> None:
        finished_status = str(finished.get("status") or status)
        run.admission.coach_reservation_audit.update(
            {
                "reservation_id": reservation_id,
                "status": finished_status,
                "finish_reason": str(finished.get("finish_reason") or finished.get("reason") or reason),
                "attempt_generation": finished.get(
                    "attempt_generation",
                    run.admission.coach_reservation_audit.get("attempt_generation"),
                ),
                "attempt_token": finished.get(
                    "attempt_token",
                    run.admission.coach_reservation_audit.get("attempt_token"),
                ),
            }
        )

    async def _ij_finish_coach_reservation(
        self,
        run: IntelligenceJobRun,
        status: str,
        reason: str,
    ) -> dict[str, Any] | None:
        """Release/commit a reservation while retaining TTL on write failure."""

        if run.admission.coach_reservation is None or self.v2_persistence is None:
            return None
        reservation_id = str(run.admission.coach_reservation.get("reservation_id") or "").strip()
        if not reservation_id:
            run.admission.coach_reservation = None
            return None
        attempt_token = str(run.admission.coach_reservation.get("attempt_token") or "").strip() or None
        attempt_generation = run.admission.coach_reservation.get("attempt_generation")
        try:
            finished = await asyncio.to_thread(
                self.v2_persistence.finish_realtime_provider_attempt,
                meeting_id=run.evidence.meeting_id,
                reservation_id=reservation_id,
                status=status,
                reason=reason,
                attempt_token=attempt_token,
                attempt_generation=attempt_generation,
                finished_at_ms=time.time_ns() // 1_000_000,
            )
        except Exception as exc:
            # Leaving the reservation event untouched is intentional: a
            # restarted worker will still see its bounded TTL and suppress
            # a duplicate Provider call during this uncertain window.
            _log.error(
                "meeting.v2.realtime_coach_reservation_finish_failed",
                meeting_id=run.evidence.meeting_id,
                job_id=str(run.job["id"]),
                reservation_id=reservation_id,
                status=status,
                error_class=type(exc).__name__,
            )
            return None
        if not isinstance(finished, Mapping):
            return None
        self._ij_record_finished_reservation(run, finished, status, reason, reservation_id)
        # A stale token means another worker owns a newer lifecycle. This
        # worker must drop its local handle even though the durable state
        # remains reserved for that newer attempt.
        run.admission.coach_reservation = None
        return dict(finished)
