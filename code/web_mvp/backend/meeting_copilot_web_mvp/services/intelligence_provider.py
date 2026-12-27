from __future__ import annotations

import time
from contextvars import ContextVar
from typing import Any, Mapping

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.pipeline_trace import classify_pipeline_failure
from meeting_copilot_web_mvp.streaming_llm_provider import OpenAICompatibleStreamingProvider
from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded

from .correction_audit import ProviderRuntimeNotConfiguredDeferred
from .derivation_policy import _ensure_llm_provider_allowed_for_derivation
from .intelligence_job_state import IntelligenceJobRun, ProviderAttemptTrace
from .provider_policy import _realtime_coach_budget_ms, _realtime_coach_soft_deadline_at_ms


class IntelligenceProviderMixin:
    def _ij_open_provider(self, run: IntelligenceJobRun) -> None:
        run.provider.config = llm_service.LlmConfig.from_env()
        if run.provider.config is None:
            raise ProviderRuntimeNotConfiguredDeferred()
        run.provider.config = llm_service.realtime_config(run.provider.config)
        _ensure_llm_provider_allowed_for_derivation(
            run.provider.config,
            allow_non_acceptance_execution=False,
        )
        raw_deadline_at_ms = run.job.get("deadline_at_ms")
        run.provider.job_deadline_at_ms = int(raw_deadline_at_ms) if raw_deadline_at_ms is not None else None
        run.provider.soft_deadline_at_ms = (
            int(run.evidence.request_metadata["frozen_at_ms"]) + 10_000
            if run.evidence.request_metadata.get("automatic_direct") is True
            else _realtime_coach_soft_deadline_at_ms(
                final_committed_at_ms=run.job.get("final_committed_at_ms"),
                fallback_created_at_ms=run.job.get("created_at_ms"),
            )
            if run.policy.coach_priority_mode == "realtime"
            else None
        )
        budget_sampled_at_ms = time.time_ns() // 1_000_000
        initial_budget_remaining_ms, initial_provider_budget_ms = _realtime_coach_budget_ms(
            deadline_at_ms=run.provider.job_deadline_at_ms,
            now_ms=budget_sampled_at_ms,
            configured_timeout_seconds=min(run.provider.config.timeout_seconds, 25.0),
        )
        if initial_budget_remaining_ms is not None and initial_budget_remaining_ms <= 0:
            raise IntelligenceDeadlineExceeded("intelligence job reached its realtime deadline before provider work")
        provider_timeout_seconds = max(
            0.001,
            min(
                float(run.provider.config.timeout_seconds),
                initial_provider_budget_ms / 1_000,
            ),
        )
        run.provider.provider = OpenAICompatibleStreamingProvider(
            base_url=run.provider.config.base_url,
            api_key=run.provider.config.api_key,
            model=run.provider.config.model,
            client=self._provider_client_for_lane("deep" if run.policy.coach_priority_mode == "deep" else "realtime"),
            timeout_seconds=provider_timeout_seconds,
            api_style=run.provider.config.api_style,
        )

    def _ij_initialize_attempt_trace(self, run: IntelligenceJobRun) -> None:
        # Keep one monotonic Provider-attempt sequence for the complete
        # handler execution. Durable job retry numbers are intentionally not
        # reused here: semantic repair, Pi, and direct fallback may each make
        # more than one handoff inside the same durable attempt.
        existing_attempts = (
            self.pipeline_traces.get(run.evidence.job_id)
            .execution_snapshot()
            .get(
                "provider_attempts",
                [],
            )
        )
        run.provider.provider_attempt_sequence = max(
            (int(attempt.get("attempt_index") or 0) for attempt in existing_attempts if isinstance(attempt, Mapping)),
            default=0,
        )
        run.provider.provider_attempt_records: dict[int, dict[str, Any]] = {}
        run.provider.provider_attempt_context: ContextVar[tuple[int, str, str] | None] = ContextVar(
            f"provider_attempt_context_{run.evidence.job_id}",
            default=None,
        )

    def _ij_provider_attempt_error_class(self, trace: ProviderAttemptTrace, error: BaseException) -> str:
        durable_error_class = str(getattr(error, "durable_error_class", "") or "").strip()
        return durable_error_class or type(error).__name__ or "provider_error"

    def _ij_start_provider_attempt(self, run: IntelligenceJobRun, branch: str, runtime: str) -> int:
        run.provider.provider_attempt_sequence += 1
        attempt_index = run.provider.provider_attempt_sequence
        normalized_branch = str(branch or "unknown").strip() or "unknown"
        normalized_runtime = str(runtime or "").strip() or None
        self.pipeline_traces.record_provider_attempt(
            run.evidence.job_id,
            attempt_index,
            branch=normalized_branch,
            runtime=normalized_runtime,
            monotonic_ns=time.monotonic_ns(),
        )
        run.provider.provider_attempt_records[attempt_index] = {
            "branch": normalized_branch,
            "runtime": normalized_runtime,
            "outcome": None,
        }
        run.provider.provider_attempt_context.set((attempt_index, normalized_branch, normalized_runtime or "unknown"))
        return attempt_index

    def _ij_finish_provider_attempt(
        self,
        trace: ProviderAttemptTrace,
        attempt_index: int,
        *,
        error: BaseException | None = None,
    ) -> None:
        record = trace.provider_attempt_records.get(attempt_index)
        if record is None or record.get("outcome") is not None:
            return
        if error is None:
            outcome = "success"
            error_class = None
            http_status = None
        else:
            outcome = classify_pipeline_failure(
                error,
                deadline_reached=isinstance(error, IntelligenceDeadlineExceeded),
            )
            error_class = self._ij_provider_attempt_error_class(trace, error)
            raw_status = getattr(error, "status_code", None)
            http_status = raw_status if type(raw_status) is int else None
        branch = str(record["branch"])
        runtime = record.get("runtime")
        self.pipeline_traces.record_provider_attempt_outcome(
            trace.job_id,
            attempt_index,
            outcome,
            branch=branch,
            runtime=runtime,
            http_status=http_status,
            error_class=error_class,
            monotonic_ns=time.monotonic_ns(),
        )
        record["outcome"] = outcome

    def _ij_revise_validation_attempt(
        self,
        run: IntelligenceJobRun,
        branch: str,
        *,
        prefer_first: bool = False,
    ) -> None:
        candidates = [
            (index, record)
            for index, record in run.provider.provider_attempt_records.items()
            if record.get("branch") == branch and record.get("outcome") == "success"
        ]
        if not candidates:
            return
        index, record = candidates[0] if prefer_first else candidates[-1]
        self.pipeline_traces.revise_provider_attempt_validation(
            run.evidence.job_id,
            index,
            branch=str(record["branch"]),
            runtime=record.get("runtime"),
            error_class="IntelligenceResponseValidationError",
        )
        record["outcome"] = "validation_error"

    def _ij_finish_provider_branch(
        self,
        run: IntelligenceJobRun,
        branch: str,
        *,
        result: Mapping[str, Any] | None = None,
        error: BaseException | None = None,
    ) -> None:
        if error is not None:
            if (
                classify_pipeline_failure(
                    error,
                    deadline_reached=isinstance(error, IntelligenceDeadlineExceeded),
                )
                == "validation_error"
            ):
                self._ij_revise_validation_attempt(run, branch)
            return
        if branch == "semantic" and isinstance(result, Mapping) and bool(result.get("repair_attempted")):
            self._ij_revise_validation_attempt(run, branch, prefer_first=True)
