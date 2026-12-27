"""Resident worker process and session ownership checks."""
from __future__ import annotations

import subprocess
import threading
import time

import pytest
from meeting_copilot_web_mvp import funasr_resident
from funasr_resident_fixtures import _BlockingPopenFactory, _BlockingProtocolStdin, _final_text, _wait_until


def test_sequential_sessions_reuse_process_finalize_keeps_worker_and_text_is_isolated(
    manager_and_factory,
):
    manager, factory = manager_and_factory

    first = manager.create_session("meeting-one")
    assert first.wait_ready(1.0) is True
    first.recognize_chunk("first-meeting-only".encode())
    first_events = first.finalize()

    process = factory.processes[0]
    assert process.poll() is None
    assert manager.completed_session_count == 1

    second = manager.create_session("meeting-two")
    assert second.wait_ready(1.0) is True
    process.emit_event({
        "event_type": "final",
        "session_id": "meeting-one",
        "segment_id": "late-stale-segment",
        "text": "must-not-leak",
    })
    second.recognize_chunk("second-meeting-only".encode())
    second_events = second.finalize()

    assert _final_text(first_events) == "first-meeting-only"
    assert _final_text(second_events) == "second-meeting-only"
    assert all("first-meeting" not in str(event.get("text")) for event in second_events)
    assert all("must-not-leak" not in str(event.get("text")) for event in second_events)
    assert first_events[-1]["segment_id"] == "meeting-one_worker-segment"
    assert second_events[-1]["segment_id"] == "meeting-two_worker-segment"
    assert first_events[-1]["confidence"] is None
    assert (
        first_events[-1]["confidence_source"]
        == funasr_resident.FUNASR_CONFIDENCE_SOURCE_UNAVAILABLE
    )
    assert process.poll() is None
    assert manager.process_start_count == 1
    assert manager.completed_session_count == 2
    assert [command["command"] for command in process.commands] == [
        "start_session",
        "audio",
        "end_session",
        "start_session",
        "audio",
        "end_session",
    ]

    args, kwargs = factory.calls[0]
    assert args[0] == ["fake-funasr-worker", "--resident"]
    assert kwargs == {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": {"FUNASR_OFFLINE": "1"},
    }


def test_worker_reported_confidence_is_preserved_with_explicit_provenance(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("reported-confidence")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    process.emit_event({
        "event_type": "partial",
        "session_id": "reported-confidence",
        "segment_id": "provider-scored",
        "text": "provider supplied this score",
        "confidence": 0.61,
    })
    _wait_until(lambda: not session._events.empty())

    events = session.recognize_chunk(b"pcm")
    session.abort()

    scored = next(event for event in events if event.get("text"))
    assert scored["confidence"] == pytest.approx(0.61)
    assert (
        scored["confidence_source"]
        == funasr_resident.FUNASR_CONFIDENCE_SOURCE_REPORTED
    )


def test_session_hotwords_are_sent_once_on_start_and_bounded(manager_and_factory):
    manager, factory = manager_and_factory

    session = manager.create_session(
        "meeting-hotwords",
        hotwords=("P99", "订单中台", "p99"),
    )
    assert session.wait_ready(1.0) is True
    session.abort()

    assert factory.processes[0].commands[0] == {
        "command": "start_session",
        "session_id": "meeting-hotwords",
        "hotwords": ["P99", "订单中台"],
    }
    with pytest.raises(ValueError, match="bounded"):
        manager.create_session("too-many", hotwords=tuple(f"term-{i}" for i in range(51)))


def test_manager_status_requires_global_worker_ready_and_records_exit(manager_and_factory):
    manager, factory = manager_and_factory

    manager.start()
    process = factory.processes[0]
    before = manager.status()
    assert before["spawned"] is True
    assert before["process_running"] is True
    assert before["process_ready"] is False
    assert before["pid"] == process.pid
    assert before["pool_mode"] == "bounded_process_per_session"
    assert before["max_worker_count"] == 2
    assert before["worker_count"] == 1
    assert before["available_worker_count"] == 2

    process.emit_event({"event_type": "ready", "provider": "funasr_realtime"})
    assert manager.wait_process_ready(1.0) is True
    assert manager.status()["process_ready"] is True

    process.crash(19)
    _wait_until(lambda: manager.status()["last_exit_code"] == 19)
    status = manager.status()
    assert status["last_error"] == "worker_exited_with_code_19"
    assert status["process_ready"] is False


def test_writer_failure_fails_session_releases_slot_and_does_not_restart_eagerly(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("writer-failure")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]

    def broken_write(_payload: bytes) -> int:
        raise BrokenPipeError("private pipe detail")

    process.stdin.write = broken_write
    session.recognize_chunk(b"audio")
    _wait_until(lambda: manager.status()["last_error"] == "worker_stdin_write_failed")

    with pytest.raises(
        funasr_resident.FunasrResidentUnavailableError,
        match="stdin write failed",
    ):
        session.recognize_chunk(b"after-failure")
    assert manager.status()["active_session_count"] == 0
    assert manager.process_start_count == 1
    assert len(factory.processes) == 1
    assert process.kill_calls == 1


def test_abort_releases_session_and_next_session_reuses_worker(manager_and_factory):
    manager, factory = manager_and_factory

    abandoned = manager.create_session("abandoned")
    assert abandoned.wait_ready(1.0) is True
    abandoned.recognize_chunk(b"discarded-text")
    abandoned.abort()

    replacement = manager.create_session("replacement")
    assert replacement.wait_ready(1.0) is True
    replacement.recognize_chunk(b"fresh-text")
    replacement_events = replacement.finalize()

    process = factory.processes[0]
    assert _final_text(replacement_events) == "fresh-text"
    assert abandoned.shutdown_diagnostics["abort"] is True
    assert process.poll() is None
    assert manager.process_start_count == 1
    assert [command["command"] for command in process.commands] == [
        "start_session",
        "audio",
        "abort_session",
        "start_session",
        "audio",
        "end_session",
    ]


def _assert_abort_drains_backlog(abandoned, generation, process):
    failures: list[Exception] = []

    def abort() -> None:
        try:
            abandoned.abort()
        except Exception as exc:  # pragma: no cover - asserted below
            failures.append(exc)

    abort_thread = threading.Thread(target=abort)
    abort_thread.start()

    def abort_is_queued() -> bool:
        with generation.write_queue.mutex:
            return any(
                isinstance(command, dict)
                and command.get("command") == "abort_session"
                for command in generation.write_queue.queue
            )

    _wait_until(abort_is_queued)
    process.stdin.release.set()
    abort_thread.join(timeout=1.0)

    assert not abort_thread.is_alive()
    assert failures == []


def test_audio_backlog_abort_reuses_same_worker_for_next_session(monkeypatch):
    monkeypatch.setattr(funasr_resident, "SESSION_ABORT_TIMEOUT_S", 1.0)
    factory = _BlockingPopenFactory()
    manager = funasr_resident.FunasrResidentWorkerManager(
        ["blocking-funasr-worker"],
        popen_factory=factory,
        max_workers=1,
    )
    try:
        abandoned = manager.create_session("backlogged-abort")
        assert abandoned.wait_ready(1.0) is True
        process = factory.processes[0]
        assert isinstance(process.stdin, _BlockingProtocolStdin)

        attempted = funasr_resident.WRITE_QUEUE_MAX_COMMANDS + 24
        for _ in range(attempted):
            abandoned.recognize_chunk(b"x")
        assert process.stdin.blocked.wait(1.0)

        generation = manager._generation
        assert generation is not None
        assert generation.write_queue.qsize() <= funasr_resident.WRITE_QUEUE_MAX_AUDIO_COMMANDS
        assert abandoned._audio_chunks_dropped > 0

        _assert_abort_drains_backlog(abandoned, generation, process)
        assert manager.status()["active_session_count"] == 0
        assert manager.process_start_count == 1
        assert process.kill_calls == 0
        assert process.poll() is None

        replacement = manager.create_session("replacement-after-backlog")
        assert replacement.wait_ready(1.0) is True
        replacement.recognize_chunk(b"fresh-text")
        replacement_events = replacement.finalize()

        assert _final_text(replacement_events) == "fresh-text"
        assert manager.process_start_count == 1
        assert len(factory.processes) == 1
        command_names = [command["command"] for command in process.commands]
        abort_index = command_names.index("abort_session")
        replacement_index = command_names.index("start_session", abort_index + 1)
        assert all(
            command.get("session_id") != abandoned.session_id
            for command in process.commands[abort_index + 1 :]
        )
        assert command_names[replacement_index:] == [
            "start_session",
            "audio",
            "end_session",
        ]
    finally:
        manager.shutdown()


def test_blocked_writer_reserves_control_capacity_and_abort_recycles_lazily(monkeypatch):
    monkeypatch.setattr(funasr_resident, "SESSION_ABORT_TIMEOUT_S", 0.03)
    factory = _BlockingPopenFactory()
    manager = funasr_resident.FunasrResidentWorkerManager(
        ["blocking-funasr-worker"],
        popen_factory=factory,
        max_workers=1,
    )
    try:
        session = manager.create_session("blocked-writer")
        assert session.wait_ready(1.0) is True
        process = factory.processes[0]
        assert isinstance(process.stdin, _BlockingProtocolStdin)

        frame = b"\0" * 6_400  # 100 ms of 16 kHz mono float32 PCM.
        attempted = funasr_resident.WRITE_QUEUE_MAX_COMMANDS + 24
        for _ in range(attempted):
            session.recognize_chunk(frame)
        assert process.stdin.blocked.wait(1.0)

        generation = manager._generation
        assert generation is not None
        assert generation.write_queue.qsize() <= funasr_resident.WRITE_QUEUE_MAX_AUDIO_COMMANDS
        assert session._audio_chunk_attempts == attempted
        assert session._audio_chunks_dropped > 0
        assert session._seq + session._audio_chunks_dropped == attempted

        started_at = time.monotonic()
        session.abort()
        elapsed = time.monotonic() - started_at

        status = manager.status()
        assert elapsed < 0.5
        assert status["active_session_count"] == 0
        assert status["worker_count"] == 1
        assert manager.process_start_count == 1
        assert len(factory.processes) == 1
        assert process.kill_calls == 1
        assert session.shutdown_diagnostics["audio_chunks_attempted"] == attempted
        assert session.shutdown_diagnostics["audio_chunks_dropped"] > 0
        assert session.shutdown_diagnostics["preview_bytes_dropped"] > 0
        assert session.shutdown_diagnostics["process_reused"] is False

        replacement = manager.create_session("replacement-after-backpressure")
        assert replacement.wait_ready(1.0) is True
        assert manager.process_start_count == 2
        assert len(factory.processes) == 2
        replacement.abort()
    finally:
        manager.shutdown()


def test_two_concurrent_sessions_get_distinct_workers_and_third_fails_closed(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    barrier = threading.Barrier(4)
    successes: list[funasr_resident.FunasrResidentSession] = []
    failures: list[Exception] = []

    def start(session_id: str) -> None:
        barrier.wait()
        try:
            successes.append(manager.create_session(session_id))
        except Exception as exc:  # exercised as part of the concurrent result
            failures.append(exc)

    threads = [
        threading.Thread(target=start, args=("concurrent-a",)),
        threading.Thread(target=start, args=("concurrent-b",)),
        threading.Thread(target=start, args=("concurrent-c",)),
    ]
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join(timeout=1.0)

    assert all(not thread.is_alive() for thread in threads)
    assert len(successes) == 2
    assert len(failures) == 1
    assert isinstance(failures[0], funasr_resident.FunasrResidentBusyError)
    assert all(session.wait_ready(1.0) for session in successes)
    assert len({session.worker_id for session in successes}) == 2
    assert manager.process_start_count == 2
    assert len(factory.processes) == 2
    assert manager.status()["active_session_count"] == 2
    for session in successes:
        session.abort()


def test_duplicate_meeting_ids_route_dual_tracks_to_isolated_workers_and_reuse_capacity(
    manager_and_factory,
):
    manager, factory = manager_and_factory

    microphone = manager.create_session("meeting-dual")
    system_audio = manager.create_session("meeting-dual")
    assert microphone.wait_ready(1.0) is True
    assert system_audio.wait_ready(1.0) is True
    assert microphone.worker_id != system_audio.worker_id
    assert manager.status()["active_session_ids"] == ["meeting-dual", "meeting-dual"]

    microphone.recognize_chunk(b"microphone-only")
    system_audio.recognize_chunk(b"system-audio-only")
    microphone_events = microphone.finalize()
    system_audio_events = system_audio.finalize()

    assert _final_text(microphone_events) == "microphone-only"
    assert _final_text(system_audio_events) == "system-audio-only"
    assert manager.completed_session_count == 2
    assert manager.status()["active_session_count"] == 0
    assert manager.status()["available_worker_count"] == 2

    replacement = manager.create_session("meeting-next")
    assert replacement.wait_ready(1.0) is True
    replacement.abort()
    assert manager.process_start_count == 2
    assert len(factory.processes) == 2


def test_shutdown_aborts_and_reaps_every_active_worker(manager_and_factory):
    manager, factory = manager_and_factory
    sessions = [
        manager.create_session("shutdown-dual"),
        manager.create_session("shutdown-dual"),
    ]
    assert all(session.wait_ready(1.0) for session in sessions)

    manager.shutdown()

    assert len(factory.processes) == 2
    assert all(process.poll() == 0 for process in factory.processes)
    assert all(process.commands[-2]["command"] == "abort_session" for process in factory.processes)
    assert all(process.commands[-1] == {"command": "shutdown"} for process in factory.processes)
    assert all(process.wait_calls >= 1 for process in factory.processes)
    assert all(process.kill_calls == 0 for process in factory.processes)
    for session in sessions:
        with pytest.raises(funasr_resident.FunasrResidentUnavailableError, match="shut down"):
            session.recognize_chunk(b"closed")


def test_crash_fails_active_session_and_automatically_restarts_only_once(manager_and_factory):
    manager, factory = manager_and_factory

    first = manager.create_session("crash-one")
    assert first.wait_ready(1.0) is True
    factory.processes[0].crash(17)

    _wait_until(lambda: manager.process_start_count == 2)
    with pytest.raises(funasr_resident.FunasrResidentUnavailableError, match="code 17"):
        first.recognize_chunk(b"after-crash")

    second = manager.create_session("crash-two")
    assert second.wait_ready(1.0) is True
    factory.processes[1].crash(23)

    _wait_until(lambda: not second.wait_ready(0))
    with pytest.raises(funasr_resident.FunasrResidentUnavailableError, match="code 23"):
        second.recognize_chunk(b"after-second-crash")
    time.sleep(0.05)
    assert manager.process_start_count == 2
    assert len(factory.processes) == 2


def test_shutdown_sends_protocol_command_reaps_process_and_closes_active_session(
    manager_and_factory,
):
    manager, factory = manager_and_factory
    session = manager.create_session("shutdown-active")
    assert session.wait_ready(1.0) is True
    process = factory.processes[0]
    generation = manager._generation
    assert generation is not None

    manager.shutdown()

    assert process.poll() == 0
    assert process.commands[-2] == {"command": "abort_session", "session_id": "shutdown-active"}
    assert process.commands[-1] == {"command": "shutdown"}
    assert process.wait_calls >= 1
    assert process.kill_calls == 0
    assert generation.writer is not None and not generation.writer.is_alive()
    assert generation.reader is not None and not generation.reader.is_alive()
    assert generation.stderr_reader is not None and not generation.stderr_reader.is_alive()
    with pytest.raises(funasr_resident.FunasrResidentUnavailableError, match="shut down"):
        session.recognize_chunk(b"closed")
    with pytest.raises(funasr_resident.FunasrResidentUnavailableError, match="shut down"):
        manager.create_session("after-shutdown")
