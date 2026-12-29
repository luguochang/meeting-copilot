from __future__ import annotations

import threading
import time

from .wire import (
    FunasrResidentBoundaryTimeoutError,
    FunasrResidentUnavailableError,
    _BoundaryAttempt,
)


def _receive_boundary(self, event):
    boundary_id = str(event.get("boundary_id") or "").strip()
    if not boundary_id:
        return
    received_at = time.monotonic()
    with self._state_lock:
        self._receive_sequence += 1
        ack_event_sequence = self._receive_sequence
        attempt = self._boundary_inflight.get(boundary_id)
        if attempt is None:
            # A legitimate ACK can only follow a command whose attempt
            # was registered before enqueue.  Do not let an unsolicited
            # or stale worker token satisfy a future boundary request.
            # A duplicate ACK for an already consumed token may still
            # enrich its bounded diagnostics, but it is never cached as
            # consumable evidence again.
            if boundary_id in self._completed_boundaries:
                self._record_boundary_ack_locked(
                    boundary_id,
                    event,
                    None,
                    received_at,
                )
            return
        # The first ACK is the causal one. A duplicate event for the
        # same token must not overwrite its payload (or turn a
        # successful non-duplicate into a later duplicate) before the
        # waiting caller consumes it.
        first_ack = boundary_id not in self._boundary_acks
        if first_ack:
            self._boundary_acks[boundary_id] = dict(event)
            attempt.ack_event_sequence = ack_event_sequence
        self._record_boundary_ack_locked(
            boundary_id,
            event,
            attempt,
            received_at,
        )
        attempt.waiter.set()
        # Boundary tokens are unique per utterance. Keep only a small
        # bounded cache so a late ACK after timeout can satisfy a safe
        # retry without allowing unbounded worker-controlled growth.
        if len(self._boundary_acks) > 128:
            oldest = next(iter(self._boundary_acks))
            self._boundary_acks.pop(oldest, None)
    return


def _needs_enqueue(already_acknowledged, attempt, enqueue_if_missing):
    if not already_acknowledged:
        # ``enqueued_at_monotonic`` is initialized when the attempt is
        # created.  Only the first caller writes the worker command;
        # retries reuse the persistent attempt state.
        if not enqueue_if_missing and not attempt.command_enqueued:
            raise FunasrResidentUnavailableError(
                "FunASR resident boundary has not been enqueued"
            )
        should_enqueue = enqueue_if_missing and not attempt.command_enqueued
    else:
        should_enqueue = False
    return should_enqueue


def _enqueue_boundary(self, boundary_id, attempt):
    # Register the command as enqueuing before handing control to
    # the manager. A synchronous test double, or an exceptionally
    # fast writer/reader pair, may deliver the ACK before the
    # manager call returns; the ACK must already have an attempt
    # and a causal enqueue timestamp to attach to.
    with self._state_lock:
        attempt.command_enqueued = True
        attempt.enqueued_at_monotonic = time.monotonic()
        diagnostic = self._get_boundary_diagnostic_locked(boundary_id)
        if diagnostic["status"] == "pending":
            diagnostic["status"] = "enqueuing"
        self._refresh_boundary_latency_locked(diagnostic, attempt)
    try:
        self._manager.flush_utterance(self, boundary_id)
        with self._state_lock:
            diagnostic = self._get_boundary_diagnostic_locked(boundary_id)
            if diagnostic["status"] == "enqueuing":
                diagnostic["status"] = "enqueued"
            self._refresh_boundary_latency_locked(diagnostic, attempt)
    except Exception:
        with self._state_lock:
            self._boundary_inflight.pop(boundary_id, None)
            self._boundary_waiters.pop(boundary_id, None)
            # If a synchronous manager delivered an ACK and then
            # reported enqueue failure, that ACK is not safe to
            # reuse for a future command.
            self._boundary_acks.pop(boundary_id, None)
            attempt.command_enqueued = False
            diagnostic = self._get_boundary_diagnostic_locked(boundary_id)
            diagnostic["status"] = "enqueue_failed"
            diagnostic["timeout_count"] = attempt.timed_out_count
        raise


def _resolve_boundary(self, boundary_id, attempt, waiter):
    with self._state_lock:
        error = self._error
        ack = self._boundary_acks.get(boundary_id)
        ack_event_sequence = attempt.ack_event_sequence
        diagnostic = self._get_boundary_diagnostic_locked(boundary_id)
        if ack is not None:
            self._boundary_inflight.pop(boundary_id, None)
            self._boundary_waiters.pop(boundary_id, None)
            self._boundary_acks.pop(boundary_id, None)
            attempt.consumed_at_monotonic = time.monotonic()
            diagnostic["ack_consumed_at_ms"] = self._boundary_timestamp_ms(
                attempt.consumed_at_monotonic
            )
            diagnostic["timeout_count"] = attempt.timed_out_count
            diagnostic["status"] = "acknowledged"
            self._completed_boundaries[boundary_id] = None
            if len(self._completed_boundaries) > 128:
                oldest = next(iter(self._completed_boundaries))
                self._completed_boundaries.pop(oldest, None)
        elif error:
            # A failure wake-up is not an ACK. Remove terminal state so
            # diagnostics remain truthful, but never stamp it as
            # consumed or completed.
            self._boundary_inflight.pop(boundary_id, None)
            self._boundary_waiters.pop(boundary_id, None)
            diagnostic["status"] = "failed"
            diagnostic["timeout_count"] = attempt.timed_out_count
            self._refresh_boundary_latency_locked(diagnostic, attempt)
        else:
            # Check under the same lock used by the reader. An ACK that
            # races the waiter deadline is therefore observed as
            # success; a genuine timeout keeps the attempt addressable
            # for a later ACK and idempotent retry.
            attempt.timed_out_count += 1
            diagnostic["status"] = "timeout"
            diagnostic["timeout_count"] = attempt.timed_out_count
            self._refresh_boundary_latency_locked(diagnostic, attempt)
            waiter.clear()
    if ack is None and error:
        raise FunasrResidentUnavailableError(error)
    if ack is None:
        raise FunasrResidentBoundaryTimeoutError(
            f"FunASR utterance boundary ACK timed out: {boundary_id}"
        )
    if error:
        raise FunasrResidentUnavailableError(error)
    # Reader dispatch is ordered: all partials written before the ACK
    # have already entered ``_events`` by this point.
    return self._drain_events(max_sequence=ack_event_sequence)


def _begin_boundary(self, boundary_id, enqueue_if_missing):
    with self._state_lock:
        if self._terminal or self._finalize_started or self._abort_started:
            raise FunasrResidentUnavailableError("FunASR resident session is closed")
        if self._error:
            raise FunasrResidentUnavailableError(self._error)
        if boundary_id in self._completed_boundaries:
            return None
        if self._boundary_inflight and boundary_id not in self._boundary_inflight:
            raise FunasrResidentUnavailableError(
                "FunASR resident session has an unresolved utterance boundary"
            )
        attempt = self._boundary_inflight.get(boundary_id)
        if attempt is None:
            if not enqueue_if_missing:
                raise FunasrResidentUnavailableError(
                    "FunASR resident session has no matching inflight boundary"
                )
            attempt = _BoundaryAttempt(waiter=threading.Event())
            self._boundary_inflight[boundary_id] = attempt
            self._boundary_waiters[boundary_id] = attempt.waiter
            self._get_boundary_diagnostic_locked(boundary_id)
        waiter = attempt.waiter
        # A late ACK can arrive after a previous timeout.  Consume it
        # without enqueueing a duplicate command.
        already_acknowledged = boundary_id in self._boundary_acks
    return attempt, waiter, already_acknowledged
