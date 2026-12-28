from __future__ import annotations

import time
from functools import partial
from typing import Any, Mapping

from meeting_copilot_web_mvp.pipeline_trace import classify_pipeline_failure
from meeting_copilot_web_mvp.realtime_intelligence import run_realtime_coach_routed, run_realtime_intelligence
from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded, IntelligenceEvidenceSuperseded

from .coach_metrics import _public_coach_agent_metrics
from .correction_audit import AutomaticCoachCorrectionDeferred
from .intelligence_job_state import IntelligenceJobRun, ProviderAttemptTrace
from .intelligence_provider_trace import _TracedPiRuntime, _TracedProvider


class IntelligenceProviderCallsMixin:
    def _ij_before_intelligence_attempt(self, run: IntelligenceJobRun, _attempt: int) -> None:
        if (
            run.provider.job_deadline_at_ms is not None
            and time.time_ns() // 1_000_000 >= run.provider.job_deadline_at_ms
        ):
            raise IntelligenceDeadlineExceeded(
                "intelligence job reached its realtime deadline before a provider attempt"
            )
        self._enforce_llm_budget(
            run.evidence.meeting_id,
            purpose="realtime_intelligence",
            config=run.provider.config,
        )
        self._ij_start_provider_attempt(run, "semantic", "direct")
        run.provider.semantic_provider_attempt_count += 1

    def _ij_record_intelligence_attempt_usage(
        self,
        run: IntelligenceJobRun,
        usage: dict[str, Any] | None,
        _attempt: int,
    ) -> None:
        self._record_llm_usage(
            run.evidence.meeting_id,
            purpose="realtime_intelligence",
            config=run.provider.config,
            usage=usage,
        )

    def _ij_before_coach_attempt(self, run: IntelligenceJobRun, _attempt: int) -> None:
        if not self._realtime_coach_enabled():
            raise IntelligenceEvidenceSuperseded("coach disabled before provider attempt")
        if run.evidence.request_metadata.get("automatic_direct") is True and run.provider.pi_coach_attempt_count == 0:
            if (
                self.v2_persistence.discussion_request_state(
                    run.evidence.meeting_id, run.evidence.request_metadata, require_latest=True
                )
                != "valid"
            ):
                raise IntelligenceEvidenceSuperseded("fresh discussion advanced before provider attempt")
        if (
            run.evidence.trigger_type == "task_due"
            and self._automatic_due_source_context(
                run.evidence.meeting_id,
                str(run.job.get("work_item_id") or ""),
                target_seq=int(run.job.get("input_transcript_seq") or 0),
            )
            != run.evidence.due_source
        ):
            raise IntelligenceEvidenceSuperseded("due coach source changed before provider attempt")
        if (
            run.provider.job_deadline_at_ms is not None
            and time.time_ns() // 1_000_000 >= run.provider.job_deadline_at_ms
        ):
            raise IntelligenceDeadlineExceeded("intelligence job reached its realtime deadline before a coach attempt")
        self._enforce_llm_budget(
            run.evidence.meeting_id,
            purpose="realtime_coach",
            config=run.provider.config,
        )
        try:
            self._defer_automatic_coach_for_correction(run.job)
        except AutomaticCoachCorrectionDeferred as exc:
            # Routing converts runtime exceptions into silent failures. Keep
            # this host wait separate and rethrow it outside that boundary.
            run.provider.coach_correction_wait = exc
            raise
        attempt_runtime = (
            "pi"
            if (
                run.policy.coach_runtime_requested == "pi"
                and run.provider.pi_coach_attempt_count == 0
                and hasattr(self.app.state.pi_coach_runtime, "evaluate")
            )
            else "direct"
        )
        self._ij_start_provider_attempt(run, "coach", attempt_runtime)
        run.provider.coach_provider_attempt_count += 1
        # This callback runs immediately before Pi hands work to its
        # runtime. Circuit, deadline-budget, and trigger-gate suppression
        # paths never reach it, so they cannot consume episode cooldown.
        if run.policy.coach_runtime_requested == "pi":
            run.provider.pi_coach_attempt_count += 1

    def _ij_record_coach_attempt_usage(
        self,
        run: IntelligenceJobRun,
        usage: dict[str, Any] | None,
        _attempt: int,
    ) -> None:
        self._record_llm_usage(
            run.evidence.meeting_id,
            purpose="realtime_coach",
            config=run.provider.config,
            usage=usage,
        )

    async def _ij_build_intelligence_call(self, run: IntelligenceJobRun) -> Any:
        try:
            result = await run_realtime_intelligence(
                request=run.evidence.request,
                provider=run.provider.traced_provider,
                before_attempt=partial(self._ij_before_intelligence_attempt, run),
                on_usage=partial(self._ij_record_intelligence_attempt_usage, run),
            )
        except BaseException as exc:
            self._ij_finish_provider_branch(run, "semantic", error=exc)
            self._record_v2_provenance_stage(
                run.job,
                "agent_tool_loop",
                status="not_required",
                reason="direct_provider_path",
            )
            self._record_v2_provenance_stage(
                run.job,
                "response_validation",
                status=("failed" if classify_pipeline_failure(exc) == "validation_error" else "unavailable"),
                reason=(
                    "response_rejected"
                    if classify_pipeline_failure(exc) == "validation_error"
                    else "provider_response_unavailable"
                ),
            )
            raise
        self._ij_finish_provider_branch(run, "semantic", result=result)
        self._record_v2_provenance_stage(
            run.job,
            "agent_tool_loop",
            status="not_required",
            reason="direct_provider_path",
        )
        self._record_v2_provenance_stage(run.job, "response_validation")
        return result

    def _ij_record_coach_call_error(self, run: IntelligenceJobRun, exc) -> None:
        self._ij_finish_provider_branch(run, "coach", error=exc)
        raw_failure_metrics = getattr(exc, "metrics", None)
        if isinstance(raw_failure_metrics, Mapping):
            run.provider.coach_runtime_failure_metrics.update(_public_coach_agent_metrics(raw_failure_metrics))
        trace_provenance = (
            self.pipeline_traces.get(run.evidence.job_id)
            .execution_snapshot()
            .get(
                "provenance",
                {},
            )
        )
        if "response_validation" not in trace_provenance:
            self._record_v2_provenance_stage(
                run.job,
                "response_validation",
                status=("failed" if classify_pipeline_failure(exc) == "validation_error" else "unavailable"),
                reason=(
                    "response_rejected"
                    if classify_pipeline_failure(exc) == "validation_error"
                    else "provider_response_unavailable"
                ),
            )

    async def _ij_build_coach_call(self, run: IntelligenceJobRun) -> Any:
        try:
            self._defer_automatic_coach_for_correction(run.job)
            result = await run_realtime_coach_routed(
                request=run.evidence.request,
                provider=run.provider.traced_provider,
                requested_runtime=run.policy.coach_runtime_requested,
                pi_runtime=run.provider.traced_pi_runtime,
                pi_provider_config={
                    "base_url": run.provider.config.base_url,
                    "api_key": run.provider.config.api_key,
                    "model": run.provider.config.model,
                    "api_style": run.provider.config.api_style,
                    "timeout_seconds": run.candidates.coach_provider_timeout_ms / 1_000,
                },
                candidate_events=run.candidates.eligible_coach_candidate_payloads,
                before_attempt=partial(self._ij_before_coach_attempt, run),
                on_usage=partial(self._ij_record_coach_attempt_usage, run),
                soft_deadline_at_ms=run.provider.soft_deadline_at_ms,
                max_provider_timeout_ms=run.candidates.coach_provider_timeout_ms,
                priority_mode=run.policy.coach_priority_mode,
            )
            if run.provider.coach_correction_wait is not None:
                raise run.provider.coach_correction_wait
        except BaseException as exc:
            self._ij_record_coach_call_error(run, exc)
            raise
        self._ij_finish_provider_branch(run, "coach", result=result)
        effective_runtime = str(result.get("runtime_used") or "").strip().lower()
        if effective_runtime != "pi":
            self._record_v2_provenance_stage(
                run.job,
                "agent_tool_loop",
                status="not_required",
                reason="direct_provider_path",
            )
            self._record_v2_provenance_stage(run.job, "response_validation")
        return result

    def _ij_initialize_branch_providers(self, run: IntelligenceJobRun) -> None:
        trace = ProviderAttemptTrace(
            run.job,
            run.evidence.meeting_id,
            run.evidence.job_id,
            run.provider.provider_attempt_records,
            run.provider.provider_attempt_context,
        )
        run.provider.traced_provider = _TracedProvider(partial(self._ij_trace_complete, trace), run.provider.provider)
        run.provider.traced_pi_runtime = _TracedPiRuntime(
            partial(self._ij_trace_evaluate, trace), self.app.state.pi_coach_runtime
        )

        run.provider.semantic_provider_attempt_count = 0

        run.provider.coach_provider_attempt_count = 0
        run.provider.pi_coach_attempt_count = 0
        run.provider.coach_correction_wait: AutomaticCoachCorrectionDeferred | None = None
        # Preserve sanitized Pi bridge metrics when the app-level soft cutoff
        # wins the race and projects an explicit timeout envelope. Without
        # this buffer, the durable fallback records only ``provider_timeout``
        # and loses queue/TTFT/tool/schema evidence needed for W0 diagnosis.
        run.provider.coach_runtime_failure_metrics: dict[str, Any] = {}
