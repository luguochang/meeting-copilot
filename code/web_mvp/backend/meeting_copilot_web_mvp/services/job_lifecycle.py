from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from .app_constants import _log


@dataclass(slots=True, eq=False, repr=False)
class LifecyclePublication:
    """Event facts and the ordered telemetry projections for one durable job."""
    event: Mapping[str, Any]
    trace: Any
    job_id: str
    meeting_id: str
    event_name: str
    error_class: str | None
    http_status: int | None
    lane: str
    agent_metrics: Mapping[str, Any] = field(init=False)
    attempt_outcome: str = field(init=False)
    availability: Mapping[str, Any] = field(init=False)
    candidate_outcome: Any = field(init=False)
    circuit_outcome: Any = field(init=False)
    coach_output: Mapping[str, Any] = field(init=False)
    current_attempts: list[Any] = field(init=False)
    job: Mapping[str, Any] = field(init=False)
    lifecycle_at_ns: int = field(init=False)
    output: Mapping[str, Any] = field(init=False)
    pi_attempted: bool = field(init=False)
    provenance_snapshot: Mapping[str, Any] = field(init=False)
    provider_attempted: bool = field(init=False)
    raw_output: Any = field(init=False)
    result_outcome: str = field(init=False)
    terminal_outcome: str = field(init=False)

    def record(self, call: Any, *args: Any, **kwargs: Any) -> Any:
        """Keep telemetry fail-open while retaining a bounded log marker."""

        try:
            return call(*args, **kwargs)
        except (KeyError, TypeError, ValueError):
            _log.debug(
                "meeting.v2.lifecycle_trace_update_skipped",
                job_id=self.job_id,
                event_name=self.event_name,
                error_class="trace_update_rejected",
            )
            return None


class JobLifecycleMixin:
    def _record_v2_job_lifecycle_published(self, event: Mapping[str, Any]) -> None:
        """Project content-free durable lifecycle facts into the trace/SLO sink."""

        job_id = str(event.get("job_id") or "").strip()
        meeting_id = str(event.get("meeting_id") or "").strip()
        if not job_id or not meeting_id:
            return
        try:
            trace = self.pipeline_traces.create(
                trace_id=job_id,
                meeting_id=meeting_id,
                job_id=job_id,
            )
        except (KeyError, TypeError, ValueError):
            # A malformed observer event must never block a durable worker.
            return

        event_name = str(event.get("event") or "unknown").strip() or "unknown"
        error_class = str(event.get("error_class") or "").strip() or None
        event_http_status = event.get("http_status")
        http_status = event_http_status if type(event_http_status) is int and 100 <= event_http_status <= 599 else None
        lane = str(event.get("lane") or "unknown").strip() or "unknown"

        publication = LifecyclePublication(
            event,
            trace,
            job_id,
            meeting_id,
            event_name,
            error_class,
            http_status,
            lane,
        )
        self._track_input_coverage(publication)
        self._lookup_trace_job(publication)
        self._trace_speech_endpoint(publication)
        self._trace_output_details(publication)
        self._classify_trace_outcome(publication)
        self._trace_provider_route(publication)
        self._trace_admission(publication)
        self._close_trace_attempts(publication)
        self._trace_attempt_boundaries(publication)
        self._trace_tool_loop(publication)
        self._trace_response_validation(publication)
        self._trace_commit_stages(publication)
        self._trace_late_result(publication)
        self._trace_terminal(publication)

    def _track_input_coverage(self, publication: LifecyclePublication) -> None:
        # Keep the per-input coverage ledger independent from the latest-job
        # projection. This makes coalescing observable without changing the
        # user-facing event payload.
        if self.v2_persistence is not None and publication.lane == "intelligence":
            coverage_status: str | None = None
            coverage_reason: str | None = None
            if publication.event_name == "job_claimed":
                coverage_status = "in_flight"
            elif publication.event_name == "terminal":
                publication.terminal_outcome = str(publication.event.get("terminal_outcome") or "").strip()
                if publication.terminal_outcome == "success":
                    coverage_status = "processed"
                elif publication.terminal_outcome in {"timeout", "cancelled", "superseded"}:
                    coverage_status = "retryable_error"
                    coverage_reason = publication.terminal_outcome or None
                else:
                    coverage_status = "terminal_error"
                    coverage_reason = str(publication.event.get("error_class") or "terminal_failure")
            elif publication.event_name == "attempt_failed":
                coverage_status = "retryable_error"
                coverage_reason = str(publication.event.get("error_class") or "attempt_failed")
            if coverage_status is not None:
                try:
                    self.v2_persistence.update_intelligence_input_coverage_for_job(
                        job_id=publication.job_id,
                        status=coverage_status,
                        run_id=publication.job_id,
                        failure_reason=coverage_reason,
                        now_ms=time.time_ns() // 1_000_000,
                    )
                except (KeyError, OSError, sqlite3.Error, TypeError, ValueError):
                    _log.debug(
                        "meeting.v2.input_coverage_update_skipped",
                        job_id=publication.job_id,
                        status=coverage_status,
                    )

    def _lookup_trace_job(self, publication: LifecyclePublication) -> None:
        publication.lifecycle_at_ns = publication.event.get("lifecycle_at_monotonic_ns")
        if type(publication.lifecycle_at_ns) is not int or publication.lifecycle_at_ns < 0:
            publication.lifecycle_at_ns = time.monotonic_ns()
        publication.record(
            publication.trace.record_provenance_stage,
            "lifecycle_lookup",
            monotonic_ns=publication.lifecycle_at_ns,
            attributes={"event": publication.event_name},
        )

        publication.job: Mapping[str, Any] = {}
        if self.v2_persistence is not None:
            try:
                loaded_job = self.v2_persistence.get_job(publication.job_id)
                if isinstance(loaded_job, Mapping):
                    publication.job = loaded_job
            except (KeyError, OSError, TypeError, ValueError):
                # The event itself remains sufficient for terminal/result
                # accounting.  Missing output only lowers provenance detail.
                pass

    def _trace_speech_endpoint(self, publication: LifecyclePublication) -> None:
        # ``speech_endpoint`` is observed when an ASR final creates the job.
        # Explicit non-speech triggers must account for the stage as
        # not-required; otherwise their terminal trace would look like a
        # missing ASR boundary rather than a correctly classified input.
        try:
            publication.provenance_snapshot = publication.trace.execution_snapshot().get("provenance") or {}
            if "speech_endpoint" not in publication.provenance_snapshot:
                trigger_type = str(publication.job.get("trigger_type") or "").strip()
                if trigger_type in {"task_due", "user_request", "answer_ready", "discussion_update"}:
                    created_at_ms = publication.job.get("created_at_ms")
                    anchor_wall_ns = time.time_ns()
                    anchor_monotonic_ns = time.monotonic_ns()
                    if type(created_at_ms) is int and 0 <= created_at_ms <= anchor_wall_ns // 1_000_000:
                        queued_at_ns = anchor_monotonic_ns - (anchor_wall_ns - created_at_ms * 1_000_000)
                        if queued_at_ns >= 0 and "job_queued" not in publication.trace.stage_marks:
                            publication.record(
                                publication.trace.mark,
                                "job_queued",
                                monotonic_ns=queued_at_ns,
                                attributes={
                                    "lane": "pi_deep",
                                    "timing_source_clock": "unix_epoch_ms",
                                    "timing_source": "durable_job_created_at_ms",
                                },
                            )
                    publication.record(
                        publication.trace.record_provenance_stage,
                        "speech_endpoint",
                        status="not_required",
                        reason=f"speech_endpoint_not_required_for_{trigger_type}",
                        monotonic_ns=publication.lifecycle_at_ns,
                    )
        except (KeyError, TypeError, ValueError):
            _log.debug(
                "meeting.v2.speech_endpoint_provenance_skipped",
                job_id=publication.job_id,
                event_name=publication.event_name,
            )

    def _trace_output_details(self, publication: LifecyclePublication) -> None:
        publication.raw_output = publication.job.get("output") if isinstance(publication.job, Mapping) else None
        publication.output = publication.raw_output if isinstance(publication.raw_output, Mapping) else {}
        raw_coach = publication.output.get("coach")
        publication.coach_output = raw_coach if isinstance(raw_coach, Mapping) else {}
        raw_metrics = publication.output.get("agent_metrics")
        if not isinstance(raw_metrics, Mapping):
            raw_metrics = publication.coach_output.get("agent_metrics")
        publication.agent_metrics = raw_metrics if isinstance(raw_metrics, Mapping) else {}
        raw_availability = publication.output.get("provider_availability")
        if not isinstance(raw_availability, Mapping):
            raw_context = publication.output.get("formal_event_context")
            raw_context = raw_context if isinstance(raw_context, Mapping) else {}
            raw_availability = raw_context.get("provider_availability")
        publication.availability = raw_availability if isinstance(raw_availability, Mapping) else {}

    def _classify_trace_outcome(self, publication: LifecyclePublication) -> None:
        availability_terminal_status = str(publication.availability.get("terminal_status") or "").strip()
        availability_terminal_reason = str(publication.availability.get("terminal_reason") or "").strip()
        availability_failure_outcome = {
            "provider_timeout": "timeout",
            "provider_rate_limit": "rate_limit",
            "provider_provider_5xx": "provider_5xx",
            "provider_transport_error": "transport_error",
            "provider_validation_error": "validation_error",
        }.get(availability_terminal_reason)
        raw_result_outcome = (
            availability_failure_outcome
            if availability_terminal_status == "failed"
            else publication.event.get("result_outcome")
            or publication.availability.get("terminal_reason")
            or publication.output.get("fallback_reason")
        )
        publication.result_outcome = str(raw_result_outcome or "failed").strip()
        # Durable terminal outcomes and Provider attempt outcomes have
        # intentionally different taxonomies.  Keep their intersection
        # explicit so ``superseded`` never gets written as a Provider outcome.
        if publication.result_outcome not in {
            "success",
            "timeout",
            "rate_limit",
            "provider_5xx",
            "transport_error",
            "cancelled",
            "validation_error",
            "failed",
            "circuit_denied",
        }:
            publication.result_outcome = "failed"
        publication.terminal_outcome = str(publication.event.get("terminal_outcome") or "failed").strip()
        if publication.terminal_outcome not in {"success", "timeout", "cancelled", "superseded", "failed"}:
            publication.terminal_outcome = "failed"

    def _trace_provider_route(self, publication: LifecyclePublication) -> None:
        provider_attempted_value = publication.availability.get("provider_attempted")
        publication.provider_attempted = (
            provider_attempted_value
            if isinstance(provider_attempted_value, bool)
            else bool(publication.availability.get("provider_attempt_count"))
        )
        if not publication.provider_attempted and isinstance(publication.agent_metrics.get("provider_attempted"), bool):
            publication.provider_attempted = bool(publication.agent_metrics.get("provider_attempted"))
        route_name = str(
            publication.availability.get("scope")
            or (
                "unknown"
                if publication.event_name != "terminal" and publication.lane == "intelligence" and not publication.availability
                else "intelligence"
                if publication.lane == "intelligence"
                else publication.lane
            )
            or "unknown"
        ).strip() or "unknown"
        if route_name == "pi_coach":
            route_name = "pi_coach"
        elif (
            publication.lane == "intelligence"
            and route_name != "unknown"
            and route_name not in {"direct_semantic", "direct_coach"}
        ):
            route_name = "direct_semantic"
        publication.candidate_outcome = str(
            publication.availability.get("candidate_outcome")
            or publication.output.get("candidate_outcome")
            or ("eligible" if publication.provider_attempted else "unknown")
        ).strip() or "unknown"
        circuit_admitted = publication.availability.get("admitted")
        if circuit_admitted is True:
            publication.circuit_outcome = "admitted"
        elif circuit_admitted is False and publication.availability:
            publication.circuit_outcome = "denied"
        else:
            publication.circuit_outcome = "not_checked"
        # ``job_claimed`` is emitted before the durable handler has produced
        # provider availability metadata, so it may bind an explicit
        # ``unknown`` placeholder.  Always submit the later lifecycle fact:
        # PipelineTrace permits one-way refinement of that placeholder while
        # still rejecting conflicting concrete routes.
        route_kwargs = {
            "monotonic_ns": publication.lifecycle_at_ns,
        }
        if publication.lane == "intelligence":
            route_kwargs.update(
                {
                    "candidate_outcome": publication.candidate_outcome,
                    "circuit_outcome": publication.circuit_outcome,
                }
            )
        publication.record(publication.trace.record_route, route_name, **route_kwargs)

    def _trace_admission(self, publication: LifecyclePublication) -> None:
        # A candidate/circuit/reservation decision is required only on the
        # intelligence lane.  Generic correction/suggestion jobs explicitly
        # mark those stages not_required instead of looking like missing data.
        if publication.lane == "intelligence":
            publication.record(
                publication.trace.record_provenance_stage,
                "candidate_gate",
                status=("observed" if publication.candidate_outcome != "unknown" else "not_observed"),
                reason=(
                    None if publication.candidate_outcome != "unknown" else "candidate_gate_not_in_lifecycle_event"
                ),
                monotonic_ns=publication.lifecycle_at_ns,
                attributes={"outcome": publication.candidate_outcome},
            )
            publication.record(
                publication.trace.record_provenance_stage,
                "circuit_admission",
                status=("observed" if publication.circuit_outcome != "not_checked" else "not_observed"),
                reason=(None if publication.circuit_outcome != "not_checked" else "circuit_not_checked"),
                monotonic_ns=publication.lifecycle_at_ns,
                attributes={"outcome": publication.circuit_outcome},
            )
            self._trace_reservation(publication)
        else:
            self._trace_other_lanes(publication)

    def _trace_reservation(self, publication: LifecyclePublication) -> None:
        reservation_status = publication.agent_metrics.get(
            "realtime_provider_reservation_status"
        ) or publication.availability.get("reservation_status")
        if reservation_status:
            publication.record(
                publication.trace.record_provenance_stage,
                "reservation",
                monotonic_ns=publication.lifecycle_at_ns,
                attributes={"status": str(reservation_status)},
            )
        elif not publication.provider_attempted and publication.candidate_outcome in {
            "none",
            "disabled",
            "cooldown_suppressed",
            "unknown",
        }:
            publication.record(
                publication.trace.record_provenance_stage,
                "reservation",
                status=("not_required" if publication.event_name == "terminal" else "not_observed"),
                reason=(
                    "provider_attempt_not_required"
                    if publication.event_name == "terminal"
                    else "reservation_pending_provider_gate"
                ),
                monotonic_ns=publication.lifecycle_at_ns,
            )
        else:
            publication.record(
                publication.trace.record_provenance_stage,
                "reservation",
                status="not_observed",
                reason="reservation_not_in_lifecycle_event",
                monotonic_ns=publication.lifecycle_at_ns,
            )

    def _trace_other_lanes(self, publication: LifecyclePublication) -> None:
        for provenance_stage in ("candidate_gate", "reservation"):
            publication.record(
                publication.trace.record_provenance_stage,
                provenance_stage,
                status="not_required",
                reason=f"{provenance_stage}_not_required_for_{publication.lane}",
                monotonic_ns=publication.lifecycle_at_ns,
            )
        publication.record(
            publication.trace.record_provenance_stage,
            "circuit_admission",
            status="not_required",
            reason=f"circuit_not_required_for_{publication.lane}",
            monotonic_ns=publication.lifecycle_at_ns,
        )
