from __future__ import annotations

import asyncio
import time
from typing import Mapping

from meeting_copilot_web_mvp.realtime_intelligence import build_realtime_coach_provenance_decision
from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded

from .app_constants import REALTIME_COACH_PI_PRIORITY_SEMANTIC_STATUS, _log
from .correction_audit import AutomaticCoachCorrectionDeferred
from .intelligence_job_state import IntelligenceJobRun
from .runtime_tasks import _pi_priority_intelligence_result


class IntelligencePiExecutionMixin:
    def _ij_build_pi_deadline_failure(self, run: IntelligenceJobRun) -> None:
        run.execution.coach_result = build_realtime_coach_provenance_decision(
            request=run.evidence.request,
            origin="pi",
            status="timed_out",
            status_reason="provider_timeout",
            decision_reason="实时教练本轮超出响应预算，迟到结果不会显示。",
        )
        run.execution.coach_result.update(
            {
                "runtime_requested": "pi",
                "runtime_used": "pi",
                "fallback_error_code": run.execution.timeout_code,
                "fallback_reason": "provider_timeout",
                "delivery_status": "too_late",
                "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
                "soft_cutoff_triggered": bool(
                    run.provider.soft_deadline_at_ms is not None
                    and time.time_ns() // 1_000_000 >= run.provider.soft_deadline_at_ms
                ),
                "late_result_discarded": run.execution.late_result_discarded,
                "agent_metrics": {
                    "fallback_suppressed": True,
                    "deadline_exceeded": True,
                    "deadline_error_code": run.execution.timeout_code,
                    "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
                    "soft_cutoff_triggered": bool(
                        run.provider.soft_deadline_at_ms is not None
                        and time.time_ns() // 1_000_000 >= run.provider.soft_deadline_at_ms
                    ),
                    "late_result_discarded": run.execution.late_result_discarded,
                },
            }
        )

    def _ij_handle_pi_deadline(self, run: IntelligenceJobRun, deadline_error) -> None:
        self._ij_finish_provider_circuit(run, deadline_error)
        # A provider call can outlive the absolute job window even
        # after the task-level timeout has cancelled its coroutine.
        # Do not let that exception escape to DurableJobExecutor:
        # escaping marks the job cancelled and leaves the user with no
        # durable coach decision to explain the missing card. Project
        # an explicit, evidence-free timeout envelope instead. The
        # transport's own cancellation/finally path still owns socket
        # cleanup; this projection is only the user-visible audit
        # record and cannot revive a late result.
        run.execution.timeout_code = str(getattr(deadline_error, "code", "") or "agent_deadline_exceeded")[:120]
        run.execution.late_result_discarded = bool(getattr(deadline_error, "late_result_discarded", False))
        if run.execution.timeout_code == "soft_deadline_exceeded":
            run.execution.coach_result = self._ij_build_soft_timeout_result(
                run,
                error_code=run.execution.timeout_code,
                late_result_discarded=run.execution.late_result_discarded,
            )
        else:
            self._ij_build_pi_deadline_failure(run)
        # Keep the common post-branch bookkeeping on the same mapping
        # while preventing it from replacing the explicit timeout
        # status with the normal deferred-success status below.
        run.execution.coach_outcome = run.execution.coach_result
        run.execution.deadline_timeout_projected = True
        run.execution.semantic_branch_status = "suppressed_by_realtime_deadline"
        run.execution.result = _pi_priority_intelligence_result(
            coach_result=run.execution.coach_result,
            model=run.provider.config.model,
        )
        run.execution.result.update(
            {
                "fallback_reason": run.execution.semantic_branch_status,
                "finish_reason": run.execution.semantic_branch_status,
                "semantic_branch_status": run.execution.semantic_branch_status,
            }
        )

    async def _ij_evaluate_priority_pi(self, run: IntelligenceJobRun) -> None:
        # Pi is the user-visible realtime contract. Starting semantic
        # extraction in parallel makes two requests compete for the same
        # gateway and lets a slow semantic response cancel a valid card.
        # Run Pi first, then project a schema-valid empty semantic result;
        # post-meeting/retry lanes can fill entities without this deadline.
        run.execution.deadline_timeout_projected = False
        coach_call = self._ij_build_coach_call(run)
        try:
            run.execution.coach_outcome = await self._ij_within_soft_deadline(run, coach_call)
        except IntelligenceDeadlineExceeded as deadline_error:
            self._ij_handle_pi_deadline(run, deadline_error)
        except asyncio.CancelledError:
            self._ij_finish_provider_circuit(run, asyncio.CancelledError())
            if run.provider.pi_coach_attempt_count == 0:
                # Cancellation before Pi hands work to its runtime is a
                # known no-attempt path, so it is safe to release now.
                try:
                    await asyncio.shield(
                        self._ij_finish_coach_reservation(run, "released", "cancelled_before_provider_attempt")
                    )
                except asyncio.CancelledError:
                    pass
            raise
        except AutomaticCoachCorrectionDeferred as exc:
            self._ij_finish_provider_circuit(run, exc)
            await self._ij_finish_coach_reservation(run, "released", "waiting_for_transcript_correction")
            raise
        except Exception as exc:
            self._ij_finish_provider_circuit(run, exc)
            if (
                run.provider.soft_deadline_at_ms is not None
                and time.time_ns() // 1_000_000 >= run.provider.soft_deadline_at_ms
            ):
                # A transport/sidecar error that surfaces only after the
                # product window is already closed is still a too-late
                # result. Keep the error class private and project the
                # same explicit silent envelope as a task timeout.
                run.execution.coach_outcome = self._ij_build_soft_timeout_result(
                    run,
                    error_code=str(getattr(exc, "code", type(exc).__name__))[:120],
                )
                run.execution.deadline_timeout_projected = True
            else:
                run.execution.coach_outcome = exc
        else:
            self._ij_finish_provider_circuit(run, run.execution.coach_outcome)

    async def _ij_settle_pi_outcome(self, run: IntelligenceJobRun) -> None:
        # Preserve the failed Pi attempt while giving a high-confidence
        # owner-gap candidate a fact-grounded local hint in the same turn.
        if not isinstance(run.execution.coach_outcome, Exception):
            run.execution.coach_outcome = self._ij_maybe_build_timeout_local_reflex(run, run.execution.coach_outcome)

        if run.admission.coach_reservation is not None and (
            run.provider.pi_coach_attempt_count == 0
            or (
                not isinstance(run.execution.coach_outcome, Exception)
                and str(run.execution.coach_outcome.get("runtime_used") or "").strip().lower() == "direct"
            )
        ):
            # Pi can return a direct fallback before its Provider is ever
            # touched. That path must release the reservation and must not
            # consume Pi episode cooldown.
            await self._ij_finish_coach_reservation(
                run,
                "released",
                "direct_fallback"
                if not isinstance(run.execution.coach_outcome, Exception)
                else "before_provider_attempt",
            )

        provider_timeout_result = (
            not isinstance(run.execution.coach_outcome, Exception)
            and run.provider.pi_coach_attempt_count > 0
            and str(run.execution.coach_outcome.get("runtime_used") or "").strip().lower() == "local_reflex"
            and (
                str(run.execution.coach_outcome.get("fallback_reason") or "").strip().lower() == "provider_timeout"
                or str(run.execution.coach_outcome.get("fallback_error_code") or "")
                in {"soft_deadline_exceeded", "agent_deadline_exceeded", "provider_timeout"}
                or str(
                    (
                        run.execution.coach_outcome.get("agent_metrics")
                        if isinstance(run.execution.coach_outcome.get("agent_metrics"), Mapping)
                        else {}
                    ).get("provider_availability_terminal_reason")
                    or ""
                )
                .strip()
                .lower()
                == "provider_timeout"
            )
        )
        if (
            run.admission.coach_reservation is not None
            and run.provider.pi_coach_attempt_count > 0
            and (run.execution.deadline_timeout_projected or provider_timeout_result)
        ):
            # The realtime cutoff is an explicit terminal decision for the
            # Provider attempt: the request is cancelled/ignored and any
            # late result is durably discarded. Release the reservation
            # now so the next eligible episode is not blocked by the
            # crash-window TTL. Projection failures intentionally skip
            # this branch and retain the reservation for recovery.
            await self._ij_finish_coach_reservation(run, "released", "provider_timeout")

    def _ij_bind_lifecycle_evidence(self, run: IntelligenceJobRun) -> None:
        run.execution.lifecycle_silent.update(
            {
                "intervention": None,
                "lifecycle_refresh": True,
                "lifecycle_refresh_previous_decision_id": str(
                    (run.candidates.lifecycle_previous_decision or {}).get("decision_id") or ""
                ),
                "lifecycle_refresh_evidence_segment_ids": [
                    paragraph.id for paragraph in run.evidence.request.new_paragraphs
                ],
                "lifecycle_refresh_evidence_quote": "\n".join(
                    paragraph.text for paragraph in run.evidence.request.new_paragraphs
                )[:2_000],
                "lifecycle_action": "deprioritize",
            }
        )

    def _ij_apply_lifecycle_refresh(self, run: IntelligenceJobRun) -> None:
        if (
            run.candidates.lifecycle_refresh
            and str(run.execution.coach_result.get("runtime_used") or "").strip().lower() == "pi"
        ):
            # The lifecycle refresh is a state transition, never a
            # second user-facing card.  Even if the model mistakenly
            # submits an intervention for already-resolved evidence,
            # retain the real Pi attempt/latency metrics while forcing
            # a durable protected-silent decision.  Persistence will
            # link this fresh decision to the prior card through
            # ``supersedes_decision_id``.
            original_coach_result = dict(run.execution.coach_result)
            run.execution.lifecycle_silent = build_realtime_coach_provenance_decision(
                request=run.evidence.request,
                origin="pi",
                status="protected_silent",
                status_reason="lifecycle_resolved",
                decision_reason="最新证据已补齐此前干预涉及的条件，旧卡已降级并保持静默。",
            )
            run.execution.lifecycle_silent.update(
                {
                    key: original_coach_result.get(key)
                    for key in (
                        "transport_mode",
                        "ttft_ms",
                        "decision_latency_ms",
                        "timings",
                        "usage",
                        "model",
                        "response_id",
                        "finish_reason",
                        "agent_metrics",
                        "runtime_requested",
                        "runtime_used",
                        "fallback_error_code",
                        "fallback_reason",
                    )
                    if original_coach_result.get(key) is not None
                }
            )
            self._ij_bind_lifecycle_evidence(run)
            run.execution.coach_result = run.execution.lifecycle_silent

    def _ij_finish_priority_result(self, run: IntelligenceJobRun) -> None:
        if isinstance(run.execution.coach_outcome, Exception):
            run.execution.coach_result = build_realtime_coach_provenance_decision(
                request=run.evidence.request,
                origin="pi",
                status="failed",
                status_reason="orchestration_failure",
                decision_reason="实时教练本轮未能形成可靠建议，已保持静默。",
            )
            _log.warning(
                "meeting.v2.realtime_coach_failed_open",
                meeting_id=run.evidence.meeting_id,
                job_id=str(run.job["id"]),
                error_class=type(run.execution.coach_outcome).__name__,
                error_detail=str(run.execution.coach_outcome),
            )
            run.execution.semantic_branch_status = "deferred_after_pi_failure"
            run.execution.semantic_branch_error_class = type(run.execution.coach_outcome).__name__
        else:
            run.execution.coach_result = run.execution.coach_outcome
            self._ij_apply_lifecycle_refresh(run)
            if run.execution.coach_result.get("fallback_error_code"):
                _log.warning(
                    "meeting.v2.realtime_coach_pi_fallback",
                    meeting_id=run.evidence.meeting_id,
                    job_id=str(run.job["id"]),
                    error_code=str(run.execution.coach_result["fallback_error_code"]),
                )
            if not run.execution.deadline_timeout_projected:
                run.execution.semantic_branch_status = REALTIME_COACH_PI_PRIORITY_SEMANTIC_STATUS
        run.execution.result = _pi_priority_intelligence_result(
            coach_result=run.execution.coach_result,
            model=run.provider.config.model,
        )
        run.execution.result["semantic_branch_status"] = run.execution.semantic_branch_status
        _log.info(
            "meeting.v2.semantic_deferred_for_pi_priority",
            meeting_id=run.evidence.meeting_id,
            job_id=str(run.job["id"]),
            status=run.execution.semantic_branch_status,
        )
