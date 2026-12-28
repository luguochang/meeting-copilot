from __future__ import annotations

from typing import Any, Mapping

from meeting_copilot_web_mvp.pipeline_trace import ui_render_requirement

from .job_lifecycle import LifecyclePublication


class TraceCompletionMixin:
    def _close_trace_attempts(self, publication: LifecyclePublication) -> None:
        publication.attempt_outcome = publication.result_outcome
        if publication.attempt_outcome == "circuit_denied":
            publication.attempt_outcome = "failed"
        open_attempts = publication.trace.open_provider_attempt_indices()
        if publication.event_name in {"attempt_failed", "terminal"}:
            for attempt_index in open_attempts:
                attempts = publication.trace.execution_snapshot().get("provider_attempts") or []
                attempt = next(
                    (item for item in attempts if int(item.get("attempt_index") or 0) == attempt_index),
                    {},
                )
                branch = str(attempt.get("branch") or publication.event.get("branch") or "unknown").strip() or "unknown"
                runtime = str(attempt.get("runtime") or publication.event.get("runtime") or "").strip() or None
                publication.record(
                    publication.trace.record_provider_attempt_outcome,
                    attempt_index,
                    publication.attempt_outcome,
                    branch=branch,
                    runtime=runtime,
                    http_status=publication.http_status,
                    error_class=publication.error_class,
                    monotonic_ns=publication.lifecycle_at_ns,
                )

    def _trace_attempt_boundaries(self, publication: LifecyclePublication) -> None:
        publication.current_attempts = publication.trace.execution_snapshot().get("provider_attempts") or []
        if publication.current_attempts:
            # record_provider_attempt()/outcome() already writes the start and
            # completion provenance.  Fill missing timing boundaries explicitly
            # without manufacturing timestamps for successful latency metrics.
            for provider_stage in ("provider_connected", "first_token"):
                if provider_stage in publication.trace.stage_marks:
                    publication.record(
                        publication.trace.record_provenance_stage,
                        provider_stage,
                        monotonic_ns=publication.trace.stage_marks[provider_stage].monotonic_ns,
                        attributes={"source": "legacy_stage_mark"},
                    )
                elif any(
                    str(item.get("runtime") or "").strip().lower() == "pi" for item in publication.current_attempts
                ):
                    publication.record(
                        publication.trace.record_provenance_stage,
                        provider_stage,
                        status="unavailable",
                        reason="bridge_response_unavailable",
                        monotonic_ns=publication.lifecycle_at_ns,
                    )
                elif any(item.get("outcome") not in {None, "success"} for item in publication.current_attempts):
                    publication.record(
                        publication.trace.record_provenance_stage,
                        provider_stage,
                        status="failed",
                        reason=publication.attempt_outcome,
                        monotonic_ns=publication.lifecycle_at_ns,
                    )
                else:
                    publication.record(
                        publication.trace.record_provenance_stage,
                        provider_stage,
                        status="not_observed",
                        reason="provider_timing_not_reported",
                        monotonic_ns=publication.lifecycle_at_ns,
                    )
        else:
            self._trace_absent_attempt(publication)

    def _trace_absent_attempt(self, publication: LifecyclePublication) -> None:
        no_attempt_reason = str(
            publication.availability.get("terminal_reason")
            or publication.output.get("fallback_reason")
            or "provider_not_attempted"
        )[:120]
        no_attempt_status = "not_required" if publication.event_name == "terminal" else "not_observed"
        if publication.event_name != "terminal":
            no_attempt_reason = "provider_attempt_not_started"
        for provider_stage in (
            "provider_attempt_start",
            "provider_connected",
            "first_token",
            "provider_completed",
        ):
            publication.record(
                publication.trace.record_provenance_stage,
                provider_stage,
                status=no_attempt_status,
                reason=no_attempt_reason,
                monotonic_ns=publication.lifecycle_at_ns,
            )

    def _trace_tool_loop(self, publication: LifecyclePublication) -> None:
        publication.provenance_snapshot = publication.trace.execution_snapshot().get("provenance") or {}
        publication.pi_attempted = any(
            str(item.get("runtime") or "").strip().lower() == "pi" for item in publication.current_attempts
        )
        tool_loop_attributes: dict[str, Any] = {}
        for metric_name in ("turns", "tool_calls"):
            metric_value = publication.agent_metrics.get(metric_name)
            if type(metric_value) is int and metric_value >= 0:
                tool_loop_attributes[metric_name] = metric_value
        if "agent_tool_loop" not in publication.provenance_snapshot:
            if publication.pi_attempted and tool_loop_attributes:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "agent_tool_loop",
                    monotonic_ns=publication.lifecycle_at_ns,
                    attributes=tool_loop_attributes,
                )
            elif publication.pi_attempted:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "agent_tool_loop",
                    status="unavailable",
                    reason="bridge_response_unavailable",
                    monotonic_ns=publication.lifecycle_at_ns,
                )
            else:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "agent_tool_loop",
                    status="not_required",
                    reason="non_pi_path",
                    monotonic_ns=publication.lifecycle_at_ns,
                )

    def _trace_response_validation(self, publication: LifecyclePublication) -> None:
        publication.provenance_snapshot = publication.trace.execution_snapshot().get("provenance") or {}
        if "response_validation" not in publication.provenance_snapshot:
            if publication.event_name == "terminal" and publication.terminal_outcome == "success":
                publication.record(
                    publication.trace.record_provenance_stage,
                    "response_validation",
                    monotonic_ns=publication.lifecycle_at_ns,
                )
            else:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "response_validation",
                    status="unavailable",
                    reason=(
                        "bridge_response_unavailable" if publication.pi_attempted else "provider_response_unavailable"
                    ),
                    monotonic_ns=publication.lifecycle_at_ns,
                )

    def _trace_commit_stages(self, publication: LifecyclePublication) -> None:
        publication.provenance_snapshot = publication.trace.execution_snapshot().get("provenance") or {}
        applied_output = publication.output.get("applied")
        if "persistence_commit" not in publication.provenance_snapshot:
            if isinstance(applied_output, Mapping):
                publication.record(
                    publication.trace.record_provenance_stage,
                    "persistence_commit",
                    monotonic_ns=publication.lifecycle_at_ns,
                    attributes={"event": "meeting.intelligence.applied"},
                )
            else:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "persistence_commit",
                    status="not_required",
                    reason="no_formal_projection",
                    monotonic_ns=publication.lifecycle_at_ns,
                )
        if "projection_commit" not in publication.provenance_snapshot:
            if isinstance(applied_output, Mapping):
                publication.record(
                    publication.trace.record_provenance_stage,
                    "projection_commit",
                    monotonic_ns=publication.lifecycle_at_ns,
                    attributes={"projection": "coach_and_semantic"},
                )
            else:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "projection_commit",
                    status="not_required",
                    reason="no_formal_projection",
                    monotonic_ns=publication.lifecycle_at_ns,
                )

    def _trace_late_result(self, publication: LifecyclePublication) -> None:
        if "late_result_guard" not in publication.provenance_snapshot:
            late_discarded = bool(
                publication.coach_output.get("late_result_discarded")
                or publication.agent_metrics.get("late_result_discarded")
            )
            delivery_status = str(publication.coach_output.get("delivery_status") or "").strip()
            publication.record(
                publication.trace.record_provenance_stage,
                "late_result_guard",
                status=("observed" if late_discarded or delivery_status else "not_required"),
                reason=(None if late_discarded or delivery_status else "no_coach_result"),
                monotonic_ns=publication.lifecycle_at_ns,
                attributes=(
                    {
                        "outcome": (
                            "discarded"
                            if late_discarded
                            else "on_time"
                            if delivery_status == "on_time"
                            else "not_applicable"
                        )
                    }
                    if late_discarded or delivery_status
                    else None
                ),
            )

    def _trace_terminal(self, publication: LifecyclePublication) -> None:
        if publication.event_name == "terminal":
            terminal_result_outcome = (
                "cancelled"
                if publication.result_outcome == "circuit_denied"
                and publication.terminal_outcome in {"timeout", "cancelled", "superseded"}
                else publication.result_outcome
            )
            if publication.terminal_outcome in {"timeout", "cancelled", "superseded"}:
                publication.record(
                    publication.trace.record_cancellation_requested,
                    result_outcome=terminal_result_outcome,
                    terminal_outcome=publication.terminal_outcome,
                    error_class=publication.error_class,
                    monotonic_ns=publication.lifecycle_at_ns,
                )
            else:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "cancel_requested",
                    status="not_required",
                    reason="terminal_not_cancelled",
                    monotonic_ns=publication.lifecycle_at_ns,
                )
            publication.record(
                publication.trace.record_terminal,
                publication.terminal_outcome,
                result_outcome=terminal_result_outcome,
                error_class=publication.error_class,
                http_status=publication.http_status,
                monotonic_ns=publication.lifecycle_at_ns,
            )
            if publication.terminal_outcome in {"timeout", "cancelled", "superseded"}:
                publication.record(
                    publication.trace.record_abort_ack,
                    local=True,
                    # The Provider/sidecar contract currently has no remote
                    # abort ACK.  Keep this capability gap explicit.
                    remote_unavailable=True,
                )
            else:
                publication.record(
                    publication.trace.record_provenance_stage,
                    "abort_ack",
                    status="not_required",
                    reason="terminal_not_cancelled",
                    monotonic_ns=publication.lifecycle_at_ns,
                )
            self._trace_ui_ack(publication)
        elif publication.event_name == "attempt_failed":
            publication.record(
                publication.trace.record_provenance_stage,
                "durable_terminal",
                status="not_required",
                reason="job_retry_pending",
                monotonic_ns=publication.lifecycle_at_ns,
            )

    def _trace_ui_ack(self, publication: LifecyclePublication) -> None:
        if "ui_rendered" in publication.trace.stage_marks:
            publication.record(
                publication.trace.record_provenance_stage,
                "ui_render_ack",
                monotonic_ns=publication.trace.stage_marks["ui_rendered"].monotonic_ns,
                attributes={"source": "legacy_ui_rendered_stage"},
            )
        else:
            ui_requirement, ui_reason = ui_render_requirement(publication.lane, publication.raw_output)
            publication.record(
                publication.trace.record_provenance_stage,
                "ui_render_ack",
                status="not_required" if ui_requirement == "not_required" else "not_observed",
                reason=(ui_reason if ui_requirement != "required" else "ui_render_ack_not_received"),
                monotonic_ns=publication.lifecycle_at_ns,
            )
