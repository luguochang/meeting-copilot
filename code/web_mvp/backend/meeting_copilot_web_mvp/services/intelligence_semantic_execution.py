from __future__ import annotations

import asyncio
from typing import Any

from meeting_copilot_web_mvp.realtime_intelligence import build_realtime_coach_provenance_decision
from meeting_copilot_web_mvp.realtime_provider_circuit import classify_realtime_provider_failure

from .app_constants import REALTIME_PROVIDER_AVAILABILITY_POLICY_VERSION, _log
from .correction_audit import AutomaticCoachCorrectionDeferred
from .intelligence_job_state import IntelligenceJobRun
from .runtime_tasks import _pi_priority_intelligence_result


class IntelligenceSemanticExecutionMixin:
    async def _ij_evaluate_parallel_branches(self, run: IntelligenceJobRun) -> None:
        try:
            intelligence_outcome, run.execution.coach_outcome = await self._ij_within_job_deadline(
                run,
                asyncio.gather(
                    self._ij_build_intelligence_call(run),
                    self._ij_build_coach_call(run),
                    return_exceptions=True,
                ),
            )
        except BaseException as exc:
            self._ij_finish_provider_circuit(run, exc)
            raise
        run.admission.circuit_outcome = next(
            (
                item
                for item in (intelligence_outcome, run.execution.coach_outcome)
                if classify_realtime_provider_failure(item) is not None
            ),
            intelligence_outcome,
        )
        if isinstance(run.execution.coach_outcome, AutomaticCoachCorrectionDeferred):
            self._ij_finish_provider_circuit(run, run.execution.coach_outcome)
            await self._ij_finish_coach_reservation(run, "released", "waiting_for_transcript_correction")
            raise run.execution.coach_outcome
        self._ij_finish_provider_circuit(run, run.admission.circuit_outcome)
        if isinstance(intelligence_outcome, BaseException):
            raise intelligence_outcome
        run.execution.result = intelligence_outcome

    def _ij_accept_parallel_coach_result(self, run: IntelligenceJobRun) -> None:
        if isinstance(run.execution.coach_outcome, BaseException):
            run.execution.coach_result = build_realtime_coach_provenance_decision(
                request=run.evidence.request,
                origin="direct_intelligence",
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
        else:
            run.execution.coach_result = run.execution.coach_outcome
            if run.execution.coach_result.get("fallback_error_code"):
                _log.warning(
                    "meeting.v2.realtime_coach_pi_fallback",
                    meeting_id=run.evidence.meeting_id,
                    job_id=str(run.job["id"]),
                    error_code=str(run.execution.coach_result["fallback_error_code"]),
                )

    async def _ij_evaluate_semantic_branch(self, run: IntelligenceJobRun) -> None:
        if (
            not run.admission.coach_circuit_suppressed
            and not run.admission.coach_reservation_suppressed
            and not run.admission.coach_budget_exhausted
        ):
            try:
                run.execution.result = await self._ij_within_job_deadline(run, self._ij_build_intelligence_call(run))
            except BaseException as exc:
                self._ij_finish_provider_circuit(run, exc)
                raise
            else:
                self._ij_finish_provider_circuit(run, run.execution.result)

    def _ij_suppressed_decision_reason(self, run: IntelligenceJobRun) -> Any:
        return (
            "同一表达片段已有正在执行的实时教练请求，本轮保持静默，等待已有结果。"
            if run.admission.coach_reservation_suppressed
            else "共享实时 Provider 尚未通过恢复探测，本轮未发起 direct semantic 请求。"
            if run.admission.coach_circuit_suppressed
            and run.admission.coach_circuit_reason == "realtime_provider_recovery_probe_required"
            else "实时 Provider 已返回限流，本轮快速静默，等待限流冷却后再试。"
            if run.admission.coach_circuit_suppressed
            and run.admission.coach_circuit_admission is not None
            and run.admission.coach_circuit_admission.snapshot.last_failure_class == "rate_limit"
            else "实时 Provider 连续失败，已在本轮快速静默，等待冷却后再试。"
            if run.admission.coach_circuit_suppressed
            else "本轮已超过 2.5 秒实时窗口，未发起必然迟到的 Pi 请求。"
            if run.candidates.soft_budget_exhausted and not run.candidates.hard_budget_exhausted
            else "实时教练剩余预算不足，未发起必然迟到的 Pi 请求。"
            if run.admission.coach_budget_exhausted
            else "同一表达片段刚完成同级或更高优先级评估，本轮不重复请求。"
            if run.candidates.coach_gate_open and run.candidates.cooldown_suppressed_candidate_keys
            else "本轮未达到实时教练介入门槛。"
            if run.policy.coach_enabled
            else "实时教练已关闭，本轮未执行介入判断。"
        )

    def _ij_build_suppressed_decision(self, run: IntelligenceJobRun) -> None:
        run.execution.coach_result = build_realtime_coach_provenance_decision(
            request=run.evidence.request,
            origin=(
                "pi"
                if run.admission.coach_budget_exhausted
                or (
                    run.admission.coach_circuit_suppressed
                    and run.admission.provider_access_scope in {"pi_realtime", "pi_deep"}
                )
                or run.admission.coach_reservation_suppressed
                else "direct_intelligence"
            ),
            status=(
                "protected_silent"
                if run.admission.coach_circuit_suppressed or run.admission.coach_reservation_suppressed
                else "timed_out"
                if run.admission.coach_budget_exhausted
                else "not_triggered"
            ),
            status_reason=(
                run.admission.coach_reservation_reason
                if run.admission.coach_reservation_suppressed
                else str(run.admission.coach_circuit_reason or "realtime_provider_circuit_open")
                if run.admission.coach_circuit_suppressed
                else "deadline_budget_exhausted"
                if run.candidates.hard_budget_exhausted
                else "soft_deadline_exceeded"
                if run.admission.coach_budget_exhausted
                else "candidate_cooldown"
                if run.candidates.coach_gate_open and run.candidates.cooldown_suppressed_candidate_keys
                else "trigger_gate"
                if run.policy.coach_enabled
                else "coach_disabled"
            ),
            decision_reason=self._ij_suppressed_decision_reason(run),
        )

    def _ij_apply_circuit_suppression(self, run: IntelligenceJobRun) -> None:
        circuit_reason = str(run.admission.coach_circuit_reason or "realtime_provider_circuit_open")
        run.execution.coach_result.update(
            {
                "runtime_requested": "pi",
                "runtime_used": None,
                "fallback_error_code": circuit_reason,
                "fallback_reason": circuit_reason,
                "agent_metrics": {
                    "realtime_circuit_state": run.admission.coach_circuit_admission.snapshot.state,
                    "realtime_circuit_reason": circuit_reason,
                    "realtime_circuit_failure_count": run.admission.coach_circuit_admission.snapshot.failure_count,
                    "realtime_circuit_retry_after_ms": run.admission.coach_circuit_admission.snapshot.retry_after_ms,
                    "realtime_circuit_half_open": run.admission.coach_circuit_admission.snapshot.half_open,
                    "realtime_circuit_identity_generation": run.admission.coach_circuit_admission.snapshot.identity_generation,
                    "realtime_circuit_last_failure_class": run.admission.coach_circuit_admission.snapshot.last_failure_class,
                    "realtime_circuit_admitted": False,
                    "provider_availability_policy": REALTIME_PROVIDER_AVAILABILITY_POLICY_VERSION,
                    "provider_access_scope": run.admission.provider_access_scope,
                    "provider_attempted": False,
                    "provider_attempt_count": 0,
                    "provider_availability_terminal": "denied",
                    "provider_availability_terminal_reason": circuit_reason,
                },
            }
        )
        # Keep a useful, deterministic card available for high-signal
        # owner/question gaps even while the shared Provider is open.
        # This path never claims a Pi attempt and retains the circuit
        # reason in the fallback envelope for audit/replay.
        run.execution.coach_result = self._ij_maybe_build_timeout_local_reflex(
            run,
            run.execution.coach_result,
            allow_without_provider_attempt=True,
        )
        # Pi and direct semantic share this admission. No fallback path
        # may reach the same unavailable gateway after a denial.
        run.execution.semantic_branch_status = "suppressed_by_realtime_provider_circuit"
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

    def _ij_apply_reservation_suppression(self, run: IntelligenceJobRun) -> None:
        run.execution.coach_result.update(
            {
                "runtime_requested": "pi",
                "runtime_used": None,
                "fallback_error_code": run.admission.coach_reservation_reason,
                "fallback_reason": run.admission.coach_reservation_reason,
                "agent_metrics": {
                    "realtime_provider_reservation_suppressed": True,
                    "realtime_provider_reservation_reason": run.admission.coach_reservation_reason,
                    "realtime_provider_reservation_conflict": run.admission.coach_reservation_conflict,
                    "realtime_circuit_admitted": bool(
                        run.admission.coach_circuit_admission.admitted
                        if run.admission.coach_circuit_admission is not None
                        else False
                    ),
                },
            }
        )
        run.execution.semantic_branch_status = "suppressed_by_realtime_provider_reservation"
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

    def _ij_apply_budget_suppression(self, run: IntelligenceJobRun) -> None:
        if run.candidates.soft_budget_exhausted and not run.candidates.hard_budget_exhausted:
            run.execution.coach_result = self._ij_build_soft_timeout_result(
                run,
                error_code="soft_deadline_exceeded",
                late_result_discarded=False,
            )
            run.execution.coach_result.update(
                {
                    "runtime_used": None,
                    "fallback_error_code": "soft_deadline_exceeded",
                    "fallback_reason": "soft_deadline_exceeded",
                }
            )
        else:
            run.execution.coach_result.update(
                {
                    "runtime_requested": "pi",
                    "runtime_used": None,
                    "fallback_error_code": "deadline_budget_exhausted",
                    "fallback_reason": "deadline_budget_exhausted",
                    "delivery_status": "too_late",
                    "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
                    "soft_cutoff_triggered": bool(run.candidates.soft_budget_exhausted),
                    "late_result_discarded": False,
                    "agent_metrics": {
                        "deadline_budget_exhausted": True,
                        "provider_timeout_ms": run.candidates.coach_provider_timeout_ms,
                        "job_budget_remaining_at_coach_start_ms": run.candidates.job_budget_remaining_at_coach_start_ms,
                        "soft_deadline_at_ms": run.provider.soft_deadline_at_ms,
                        "soft_cutoff_triggered": bool(run.candidates.soft_budget_exhausted),
                        "late_result_discarded": False,
                    },
                }
            )
