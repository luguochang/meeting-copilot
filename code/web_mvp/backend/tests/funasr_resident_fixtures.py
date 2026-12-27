"""Fixtures for resident worker protocol and lifecycle tests."""
from __future__ import annotations

import base64
import json
import queue
import subprocess
import threading
import time
from typing import Any

import pytest
from meeting_copilot_web_mvp import funasr_resident


_EOF = object()


class _QueueLineStream:
    def __init__(self) -> None:
        self._items: queue.Queue[bytes | object] = queue.Queue()
        self._closed = False
        self._lock = threading.Lock()

    def __iter__(self):
        while True:
            item = self._items.get()
            if item is _EOF:
                return
            yield item

    def emit(self, payload: dict[str, Any] | bytes | str) -> None:
        if isinstance(payload, dict):
            line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        elif isinstance(payload, str):
            line = payload.encode("utf-8")
        else:
            line = payload
        with self._lock:
            if self._closed:
                return
            self._items.put(line)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._items.put(_EOF)


class _ProtocolStdin:
    def __init__(self, process: "_FakePopen") -> None:
        self._process = process
        self._buffer = b""
        self.writes: list[bytes] = []
        self.closed = False

    def write(self, payload: bytes) -> int:
        if self._process.poll() is not None:
            raise BrokenPipeError("resident worker has exited")
        self.writes.append(payload)
        self._buffer += payload
        while b"\n" in self._buffer:
            raw_line, self._buffer = self._buffer.split(b"\n", 1)
            if raw_line:
                self._process.handle_command(json.loads(raw_line.decode("utf-8")))
        return len(payload)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakePopen:
    _next_pid = 20_000

    def __init__(self, command: list[str]) -> None:
        self.command = command
        self.stdout = _QueueLineStream()
        self.stderr = _QueueLineStream()
        self.stdin = _ProtocolStdin(self)
        self.commands: list[dict[str, Any]] = []
        self._session_text: dict[str, list[str]] = {}
        self._active_session_id: str | None = None
        self.flush_events: dict[str, list[dict[str, Any]]] = {}
        self.flush_ack_mode = "immediate"
        self.flush_ack_boundary_id: str | None = None
        self._returncode: int | None = None
        self._exit_event = threading.Event()
        self._exit_lock = threading.Lock()
        self.wait_calls = 0
        self.kill_calls = 0
        self.pid = self.__class__._next_pid
        self.__class__._next_pid += 1

    def handle_command(self, command: dict[str, Any]) -> None:
        self.commands.append(command)
        command_name = command.get("command")
        session_id = str(command.get("session_id") or "")
        if command_name == "start_session":
            self._active_session_id = session_id
            self._session_text[session_id] = []
            self.emit_event({"event_type": "session_started", "session_id": session_id})
            return
        if command_name == "audio":
            assert session_id == self._active_session_id
            pcm = base64.b64decode(str(command["pcm_base64"]))
            self._session_text[session_id].append(pcm.decode("utf-8"))
            return
        if command_name == "flush_utterance":
            assert session_id == self._active_session_id
            boundary_id = str(command["boundary_id"])
            for event in self.flush_events.get(boundary_id, []):
                self.emit_event(event)
            if self.flush_ack_mode == "immediate":
                self.emit_event({
                    "event_type": "utterance_boundary_complete",
                    "session_id": session_id,
                    "boundary_id": self.flush_ack_boundary_id or boundary_id,
                    "duplicate": False,
                })
            elif self.flush_ack_mode == "wrong_token":
                self.emit_event({
                    "event_type": "utterance_boundary_complete",
                    "session_id": session_id,
                    "boundary_id": self.flush_ack_boundary_id or f"{boundary_id}-other",
                    "duplicate": False,
                })
            return
        if command_name == "end_session":
            assert session_id == self._active_session_id
            self.emit_event({
                "event_type": "final",
                "session_id": session_id,
                "segment_id": "worker-segment",
                "text": "".join(self._session_text.pop(session_id, [])),
            })
            self.emit_event({"event_type": "session_ended", "session_id": session_id})
            self._active_session_id = None
            return
        if command_name == "abort_session":
            assert session_id == self._active_session_id
            self._session_text.pop(session_id, None)
            self._active_session_id = None
            self.emit_event({"event_type": "session_aborted", "session_id": session_id})
            return
        if command_name == "shutdown":
            self._finish(0)

    def emit_event(self, event: dict[str, Any]) -> None:
        self.stdout.emit(event)

    def crash(self, exit_code: int) -> None:
        self._finish(exit_code)

    def poll(self) -> int | None:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        if not self._exit_event.wait(timeout):
            raise subprocess.TimeoutExpired(self.command, timeout)
        assert self._returncode is not None
        return self._returncode

    def kill(self) -> None:
        self.kill_calls += 1
        self._finish(-9)

    def _finish(self, exit_code: int) -> None:
        with self._exit_lock:
            if self._returncode is not None:
                return
            self._returncode = exit_code
            self._exit_event.set()
            self.stdout.close()
            self.stderr.close()


class _FakePopenFactory:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.processes: list[_FakePopen] = []

    def __call__(self, *args: Any, **kwargs: Any) -> _FakePopen:
        self.calls.append((args, kwargs))
        process = _FakePopen(list(args[0]))
        self.processes.append(process)
        return process


class _BlockingProtocolStdin(_ProtocolStdin):
    """Let START through, then emulate a child that stopped reading stdin."""

    def __init__(self, process: "_FakePopen") -> None:
        super().__init__(process)
        self.blocked = threading.Event()
        self.release = threading.Event()

    def write(self, payload: bytes) -> int:
        command = json.loads(payload.decode("utf-8"))
        if command.get("command") != "start_session":
            self.blocked.set()
            while self._process.poll() is None and not self.release.wait(0.005):
                pass
        return super().write(payload)


class _BlockingPopen(_FakePopen):
    def __init__(self, command: list[str]) -> None:
        super().__init__(command)
        self.stdin = _BlockingProtocolStdin(self)


class _BlockingPopenFactory(_FakePopenFactory):
    def __call__(self, *args: Any, **kwargs: Any) -> _FakePopen:
        self.calls.append((args, kwargs))
        process = _BlockingPopen(list(args[0]))
        self.processes.append(process)
        return process


@pytest.fixture
def manager_and_factory():
    factory = _FakePopenFactory()
    manager = funasr_resident.FunasrResidentWorkerManager(
        ["fake-funasr-worker"],
        environment={"FUNASR_OFFLINE": "1"},
        popen_factory=factory,
    )
    yield manager, factory
    manager.shutdown()


def _final_text(events: list[dict[str, Any]]) -> str:
    return next(event["text"] for event in events if event.get("event_type") == "final")


def _wait_until(predicate, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition was not reached before timeout")
