"""Resident flush command, late ACK, and boundary diagnostics checks."""
from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from meeting_copilot_web_mvp import funasr_resident
from funasr_resident_fixtures import _final_text, _wait_until


def test_flush_utterance_ignores_other_boundary_token_and_times_out_bounded(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-token")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    process.flush_ack_mode = "wrong_token"
    started = time.monotonic()

    with pytest.raises(funasr_resident.FunasrResidentBoundaryTimeoutError):
        session.flush_utterance("flush-token:utterance:1:boundary-1", timeout=0.04)

    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert len([command for command in process.commands if command["command"] == "flush_utterance"]) == 1
    assert session._terminal is False
    process.flush_ack_mode = "immediate"
    session.abort()


def test_flush_timeout_keeps_session_usable_for_end_session(manager_and_factory):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-end")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    process.flush_ack_mode = "wrong_token"
    boundary_id = "flush-end:utterance:1:boundary-1"

    with pytest.raises(funasr_resident.FunasrResidentBoundaryTimeoutError):
        session.flush_utterance(boundary_id, timeout=0.03)

    process.flush_ack_mode = "immediate"
    session.recognize_chunk(b"retained-audio")
    events = session.finalize()

    assert _final_text(events) == "retained-audio"
    assert process.commands[-1] == {
        "command": "end_session",
        "session_id": "flush-end",
    }


def test_flush_late_ack_retry_consumes_ack_without_second_command(manager_and_factory):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-retry")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    boundary_id = "flush-retry:utterance:1:boundary-1"
    process.flush_ack_mode = "wrong_token"

    with pytest.raises(funasr_resident.FunasrResidentBoundaryTimeoutError):
        session.flush_utterance(boundary_id, timeout=0.03)
    flush_count = len([command for command in process.commands if command["command"] == "flush_utterance"])

    process.emit_event({
        "event_type": "utterance_boundary_complete",
        "session_id": "flush-retry",
        "boundary_id": boundary_id,
        "duplicate": False,
    })
    _wait_until(lambda: boundary_id in session._boundary_acks)
    events = session.flush_utterance(boundary_id, timeout=0.1)

    assert events == []
    # The consumed token remains idempotent for all subsequent reads even
    # though the one-shot ACK payload has left the compatibility cache.
    assert session.flush_utterance(boundary_id, timeout=0.1) == []
    assert session.flush_utterance(boundary_id, timeout=0.1) == []
    assert boundary_id not in session._boundary_acks
    assert len([command for command in process.commands if command["command"] == "flush_utterance"]) == flush_count
    session.abort()


def test_flush_registers_attempt_before_synchronous_ack_and_ignores_unsolicited_ack():
    class SynchronousAckManager:
        worker_id = 17

        def __init__(self):
            self.flush_calls: list[str] = []

        def flush_utterance(self, session, boundary_id):
            attempt = session._boundary_inflight.get(boundary_id)
            assert attempt is not None
            assert attempt.command_enqueued is True
            assert attempt.enqueued_at_monotonic is not None
            self.flush_calls.append(boundary_id)
            session._receive(
                {
                    "event_type": "utterance_boundary_complete",
                    "session_id": session.session_id,
                    "boundary_id": boundary_id,
                    "duplicate": False,
                }
            )

    manager = SynchronousAckManager()
    session = funasr_resident.FunasrResidentSession(manager, "flush-sync-ack")
    boundary_id = "flush-sync-ack:utterance:1:boundary-1"

    # A token not causally linked to a locally registered command cannot be
    # cached and used to forge a future successful flush.
    session._receive(
        {
            "event_type": "utterance_boundary_complete",
            "session_id": session.session_id,
            "boundary_id": boundary_id,
            "duplicate": False,
        }
    )
    assert boundary_id not in session._boundary_acks

    assert session.flush_utterance(boundary_id, timeout=0.1) == []

    assert manager.flush_calls == [boundary_id]
    assert boundary_id in session._completed_boundaries
    diagnostic = session.boundary_diagnostics[0]
    assert diagnostic["status"] == "acknowledged"
    assert diagnostic["ack_received_at_ms"] >= diagnostic["enqueued_at_ms"]
    assert diagnostic["ack_consumed_at_ms"] >= diagnostic["ack_received_at_ms"]


def test_flush_enqueue_failure_discards_synchronous_ack_and_allows_no_forged_retry():
    class FailingAfterAckManager:
        worker_id = 18

        def flush_utterance(self, session, boundary_id):
            session._receive(
                {
                    "event_type": "utterance_boundary_complete",
                    "session_id": session.session_id,
                    "boundary_id": boundary_id,
                    "duplicate": False,
                }
            )
            raise RuntimeError("queue write failed after simulated ACK")

    manager = FailingAfterAckManager()
    session = funasr_resident.FunasrResidentSession(manager, "flush-enqueue-failure")
    boundary_id = "flush-enqueue-failure:utterance:1:boundary-1"

    with pytest.raises(RuntimeError, match="queue write failed"):
        session.flush_utterance(boundary_id, timeout=0.1)
    assert boundary_id not in session._boundary_acks
    assert boundary_id not in session._boundary_inflight
    assert boundary_id not in session._completed_boundaries


@pytest.mark.parametrize("invalid_timeout", [float("nan"), float("inf"), -float("inf"), 0])
def test_flush_rejects_nonfinite_or_nonpositive_timeout(manager_and_factory, invalid_timeout):
    manager, _factory = manager_and_factory
    session = manager.create_session("flush-invalid-timeout")
    assert session.wait_ready(1.0) is True

    with pytest.raises(ValueError, match="finite positive"):
        session.flush_utterance("flush-invalid-timeout:utterance:1:boundary-1", invalid_timeout)
    session.abort()


def test_worker_failure_does_not_mark_unacknowledged_boundary_as_consumed(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-worker-failure")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    process.flush_ack_mode = "none"
    boundary_id = "flush-worker-failure:utterance:1:boundary-1"
    failures: list[Exception] = []

    def flush() -> None:
        try:
            session.flush_utterance(boundary_id, timeout=0.8)
        except Exception as exc:  # pragma: no branch - asserted below
            failures.append(exc)

    thread = threading.Thread(target=flush)
    thread.start()
    _wait_until(
        lambda: any(
            command.get("command") == "flush_utterance"
            for command in process.commands
        )
    )
    process.crash(23)
    thread.join(timeout=1.0)

    assert not thread.is_alive()
    assert len(failures) == 1
    assert isinstance(failures[0], funasr_resident.FunasrResidentUnavailableError)
    assert not isinstance(
        failures[0],
        funasr_resident.FunasrResidentBoundaryTimeoutError,
    )
    assert boundary_id not in session._boundary_inflight
    assert boundary_id not in session._boundary_waiters
    assert boundary_id not in session._boundary_acks
    assert boundary_id not in session._completed_boundaries
    diagnostic = session.boundary_diagnostics[0]
    assert diagnostic["status"] == "failed"
    assert diagnostic["ack_received_at_ms"] is None
    assert diagnostic["ack_consumed_at_ms"] is None
    assert diagnostic["ack_latency_ms"] is None


def test_unresolved_boundary_rejects_different_token_without_second_enqueue(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-unresolved")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    process.flush_ack_mode = "none"
    first_boundary = "flush-unresolved:utterance:1:boundary-1"

    with pytest.raises(funasr_resident.FunasrResidentBoundaryTimeoutError):
        session.flush_utterance(first_boundary, timeout=0.02)
    with pytest.raises(
        funasr_resident.FunasrResidentUnavailableError,
        match="unresolved utterance boundary",
    ):
        session.flush_utterance(
            "flush-unresolved:utterance:2:boundary-2",
            timeout=0.02,
        )

    assert [
        command["boundary_id"]
        for command in process.commands
        if command["command"] == "flush_utterance"
    ] == [first_boundary]
    session.abort()


def test_flush_retries_persistent_inflight_attempt_without_reenqueueing(
    manager_and_factory,
):
    """A caller timeout must not turn a still-draining command into a duplicate."""

    manager, factory = manager_and_factory
    session = manager.create_session("flush-persistent-retry")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    boundary_id = "flush-persistent-retry:utterance:1:boundary-1"
    process.flush_ack_mode = "wrong_token"

    with pytest.raises(funasr_resident.FunasrResidentBoundaryTimeoutError):
        session.flush_utterance(boundary_id, timeout=0.02)
    with pytest.raises(funasr_resident.FunasrResidentBoundaryTimeoutError):
        session.flush_utterance(boundary_id, timeout=0.02)

    # The second wait reused the original in-flight command.  Enqueueing a
    # second flush here could cause duplicate inference or reset the worker
    # state twice when the first command eventually completes.
    assert len(
        [command for command in process.commands if command["command"] == "flush_utterance"]
    ) == 1
    attempt = session._boundary_inflight[boundary_id]
    assert attempt.command_enqueued is True
    assert attempt.timed_out_count == 2
    assert session.boundary_diagnostics[0]["status"] == "timeout"
    assert session.boundary_diagnostics[0]["timeout_count"] == 2

    process.emit_event(
        {
            "event_type": "utterance_boundary_complete",
            "session_id": "flush-persistent-retry",
            "boundary_id": boundary_id,
            "duplicate": False,
        }
    )
    _wait_until(lambda: boundary_id in session._boundary_acks)
    assert session.flush_utterance(boundary_id, timeout=0.1) == []
    assert boundary_id not in session._boundary_inflight
    assert boundary_id in session._completed_boundaries
    assert len(
        [command for command in process.commands if command["command"] == "flush_utterance"]
    ) == 1
    session.abort()


def _check_timeout_and_emit_late_ack(session, process, boundary_id):
    timed_out = session.boundary_diagnostics
    assert len(timed_out) == 1
    assert timed_out[0]["boundary_id"] == boundary_id
    assert timed_out[0]["status"] == "timeout"
    assert timed_out[0]["enqueued_at_ms"] is not None
    assert timed_out[0]["ack_received_at_ms"] is None
    assert timed_out[0]["ack_consumed_at_ms"] is None
    assert timed_out[0]["ack_latency_ms"] is None
    assert timed_out[0]["timeout_count"] == 1

    process.emit_event(
        {
            "event_type": "utterance_boundary_complete",
            "session_id": "flush-diagnostics",
            "boundary_id": boundary_id,
            "utterance_index": 3,
            "duplicate": False,
            "drain_ms": 4.5,
            "skipped_preview_bytes": 128,
            "skipped_silence_bytes": 64,
            "inference_calls": 6,
            "inference_max_ms": 5142.2,
            # Worker payload fields outside the diagnostics allowlist must not
            # leak into the exported lifecycle evidence.
            "command": "should-not-be-exported",
        }
    )


def test_boundary_diagnostics_track_timeout_late_ack_and_consumption(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-diagnostics")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    boundary_id = "flush-diagnostics:utterance:1:boundary-1"
    process.flush_ack_mode = "wrong_token"

    with pytest.raises(funasr_resident.FunasrResidentBoundaryTimeoutError):
        session.flush_utterance(boundary_id, timeout=0.02)

    _check_timeout_and_emit_late_ack(session, process, boundary_id)
    _wait_until(lambda: boundary_id in session._boundary_acks)
    process.flush_ack_mode = "immediate"
    assert session.flush_utterance(boundary_id, timeout=0.1) == []

    acknowledged = session.boundary_diagnostics
    assert acknowledged == [
        {
            "boundary_id": boundary_id,
            "status": "acknowledged",
            "enqueued_at_ms": acknowledged[0]["enqueued_at_ms"],
            "ack_received_at_ms": acknowledged[0]["ack_received_at_ms"],
            "ack_consumed_at_ms": acknowledged[0]["ack_consumed_at_ms"],
            "ack_latency_ms": acknowledged[0]["ack_latency_ms"],
            "timeout_count": 1,
            "duplicate": False,
            "utterance_index": 3,
            "drain_ms": 4.5,
            "skipped_preview_bytes": 128,
            "skipped_silence_bytes": 64,
            "inference_calls": 6,
            "inference_max_ms": 5142.2,
        }
    ]
    item = acknowledged[0]
    assert item["ack_received_at_ms"] >= item["enqueued_at_ms"]
    assert item["ack_consumed_at_ms"] >= item["ack_received_at_ms"]
    assert item["ack_latency_ms"] >= 0
    assert "command" not in item
    assert "environment" not in item
    assert "api_key" not in item

    session.abort()
    assert session.shutdown_diagnostics["boundary_diagnostics"] == acknowledged


def test_boundary_diagnostics_are_bounded_and_worker_payload_free(manager_and_factory):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-diagnostics-bounded")
    assert session.wait_ready(1.0) is True

    for index in range(funasr_resident.MAX_BOUNDARY_DIAGNOSTICS + 7):
        boundary_id = f"boundary-{index}"
        session.flush_utterance(boundary_id, timeout=0.1)
        # The worker's ACK is already consumed above; enrich the tracked item
        # with fields that are deliberately outside the export allowlist.
        session._receive(
            {
                "event_type": "utterance_boundary_complete",
                "session_id": "flush-diagnostics-bounded",
                "boundary_id": boundary_id,
                "utterance_index": index,
                "duplicate": bool(index % 2),
                "drain_ms": 1.0,
                "skipped_silence_bytes": 0,
                "secret_payload": "must-not-be-exported",
            }
        )

    diagnostics = session.boundary_diagnostics
    assert len(diagnostics) == funasr_resident.MAX_BOUNDARY_DIAGNOSTICS
    assert diagnostics[0]["boundary_id"] == "boundary-7"
    assert diagnostics[-1]["boundary_id"] == "boundary-134"
    assert all("secret_payload" not in item for item in diagnostics)
    assert all(set(item) == {
        "boundary_id",
        "status",
        "enqueued_at_ms",
        "ack_received_at_ms",
        "ack_consumed_at_ms",
        "ack_latency_ms",
        "timeout_count",
        "duplicate",
        "utterance_index",
        "drain_ms",
        "skipped_preview_bytes",
        "skipped_silence_bytes",
        "inference_calls",
        "inference_max_ms",
    } for item in diagnostics)
    session.abort()


def test_same_boundary_concurrent_flushes_share_inflight_attempt_and_completion(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("flush-concurrent")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    process.flush_ack_mode = "none"
    boundary_id = "flush-concurrent:utterance:1:boundary-1"
    results: list[list[dict[str, Any]]] = []
    failures: list[Exception] = []

    def flush() -> None:
        try:
            results.append(session.flush_utterance(boundary_id, timeout=0.8))
        except Exception as exc:  # pragma: no cover - assertion below reports it
            failures.append(exc)

    first = threading.Thread(target=flush)
    second = threading.Thread(target=flush)
    first.start()
    _wait_until(
        lambda: len(
            [command for command in process.commands if command["command"] == "flush_utterance"]
        )
        == 1
    )
    second.start()
    # The second caller must wait on the first in-flight boundary and must not
    # enqueue a duplicate command before the ACK arrives.
    time.sleep(0.03)
    assert len(
        [command for command in process.commands if command["command"] == "flush_utterance"]
    ) == 1

    process.emit_event({
        "event_type": "utterance_boundary_complete",
        "session_id": "flush-concurrent",
        "boundary_id": boundary_id,
        "duplicate": False,
    })
    first.join(timeout=1.0)
    second.join(timeout=1.0)

    assert not first.is_alive() and not second.is_alive()
    assert failures == []
    assert len(results) == 2
    assert len(
        [command for command in process.commands if command["command"] == "flush_utterance"]
    ) == 1
    # A completed token is idempotent even after both original callers return.
    assert session.flush_utterance(boundary_id, timeout=0.05) == []
    assert len(
        [command for command in process.commands if command["command"] == "flush_utterance"]
    ) == 1
    session.abort()
