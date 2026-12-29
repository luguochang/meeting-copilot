from __future__ import annotations

import base64
import json
import queue
import subprocess
import threading
import time
from typing import Any, Callable, Mapping, Sequence

from .session import FunasrResidentSession
from .wire import (
    PROCESS_WAIT_TIMEOUT_S,
    SESSION_ABORT_TIMEOUT_S,
    SESSION_FINALIZE_MAX_TIMEOUT_S,
    WRITE_QUEUE_MAX_AUDIO_COMMANDS,
    WRITE_QUEUE_MAX_COMMANDS,
    FunasrResidentBusyError,
    FunasrResidentUnavailableError,
    _normalize_session_hotwords,
    _WorkerGeneration,
)


class _FunasrResidentWorkerSlot:
    """Own one model process and serialize sessions within that process."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        environment: Mapping[str, str] | None = None,
        popen_factory: Callable[..., Any] = subprocess.Popen,
        worker_id: int = 1,
    ) -> None:
        self.worker_id = worker_id
        self._command = [*command, "--resident"]
        self._environment = dict(environment) if environment is not None else None
        self._popen_factory = popen_factory
        self._lock = threading.RLock()
        self._generation: _WorkerGeneration | None = None
        self._active_session: FunasrResidentSession | None = None
        self._shutdown = False
        self._automatic_restart_used = False
        self._last_exit_code: int | None = None
        self._last_error: str | None = None
        self.process_start_count = 0
        self.completed_session_count = 0

    def start(self) -> None:
        """Spawn the model process without claiming a meeting session."""
        with self._lock:
            if self._shutdown:
                raise FunasrResidentUnavailableError("FunASR resident worker manager is shut down")
            self._ensure_generation_locked()

    def wait_process_ready(self, timeout: float | None = None) -> bool:
        with self._lock:
            generation = self._generation
            if generation is None or generation.terminal:
                return False
        if not generation.ready_event.wait(timeout):
            return False
        with self._lock:
            return (
                self._generation is generation
                and not generation.terminal
                and generation.process.poll() is None
                and generation.ready_at_monotonic is not None
            )

    def status(self) -> dict[str, Any]:
        with self._lock:
            generation = self._generation
            process_running = bool(
                generation is not None
                and not generation.terminal
                and generation.process.poll() is None
            )
            process_ready = bool(
                process_running
                and generation is not None
                and generation.ready_at_monotonic is not None
            )
            return {
                "schema_version": "funasr_resident_status.v1",
                "worker_id": self.worker_id,
                "spawned": generation is not None,
                "process_running": process_running,
                "process_ready": process_ready,
                "pid": int(getattr(generation.process, "pid", 0) or 0) if process_running and generation else None,
                "generation": generation.number if generation is not None else None,
                "active_session_id": self._active_session.session_id if self._active_session is not None else None,
                "process_start_count": self.process_start_count,
                "completed_session_count": self.completed_session_count,
                "last_exit_code": self._last_exit_code,
                "last_error": self._last_error,
            }

    def create_session(
        self,
        session_id: str,
        *,
        hotwords: Sequence[str] = (),
    ) -> FunasrResidentSession:
        if not session_id.strip():
            raise ValueError("session_id must not be empty")
        normalized_hotwords = _normalize_session_hotwords(hotwords)
        with self._lock:
            if self._shutdown:
                raise FunasrResidentUnavailableError("FunASR resident worker manager is shut down")
            if self._active_session is not None:
                raise FunasrResidentBusyError(
                    f"FunASR resident worker is already serving {self._active_session.session_id}"
                )
            generation = self._ensure_generation_locked()
            session = FunasrResidentSession(self, session_id)
            self._active_session = session
            try:
                start_command: dict[str, Any] = {
                    "command": "start_session",
                    "session_id": session_id,
                }
                if normalized_hotwords:
                    start_command["hotwords"] = list(normalized_hotwords)
                self._enqueue_locked(generation, start_command)
            except Exception:
                self._active_session = None
                raise
            return session

    def send_audio(self, session: FunasrResidentSession, pcm: bytes) -> bool:
        if not pcm:
            return True
        with self._lock:
            generation = self._require_active_generation_locked(session)
            # Audio is a lossy preview plane; the backend retains complete raw
            # PCM for authoritative refinement. Keep capacity for FLUSH/abort so
            # sustained input cannot make lifecycle control itself fail.
            if generation.write_queue.qsize() >= WRITE_QUEUE_MAX_AUDIO_COMMANDS:
                return False
            self._enqueue_locked(generation, {
                "command": "audio",
                "session_id": session.session_id,
                "pcm_base64": base64.b64encode(pcm).decode("ascii"),
            })
            return True

    def flush_utterance(
        self,
        session: FunasrResidentSession,
        boundary_id: str,
    ) -> None:
        with self._lock:
            generation = self._require_active_generation_locked(session)
            self._enqueue_locked(generation, {
                "command": "flush_utterance",
                "session_id": session.session_id,
                "boundary_id": boundary_id,
            })

    def end_session(self, session: FunasrResidentSession) -> None:
        with self._lock:
            generation = self._require_active_generation_locked(session)
            self._enqueue_locked(generation, {
                "command": "end_session",
                "session_id": session.session_id,
            })
        timeout_s = min(
            SESSION_FINALIZE_MAX_TIMEOUT_S,
            max(PROCESS_WAIT_TIMEOUT_S, 5.0 + session._seq * 0.3 * 2.0),
        )
        if not session._ended_event.wait(timeout_s):
            session._fail("FunASR resident session finalization timed out")
            self._recycle_unresponsive_generation(generation, session)
        with self._lock:
            if self._active_session is session:
                self._active_session = None
                self.completed_session_count += 1
                self._automatic_restart_used = False

    def abort_session(self, session: FunasrResidentSession) -> bool:
        recycle = False
        with self._lock:
            if self._active_session is not session:
                return True
            generation = self._generation
            if generation is None or generation.terminal:
                self._active_session = None
                return False
            try:
                self._enqueue_locked(generation, {
                    "command": "abort_session",
                    "session_id": session.session_id,
                })
            except FunasrResidentUnavailableError:
                recycle = True
        if not recycle and not session._aborted_event.wait(SESSION_ABORT_TIMEOUT_S):
            recycle = True
        if recycle:
            self._recycle_unresponsive_generation(generation, session)
        with self._lock:
            if self._active_session is session:
                self._active_session = None
        return not recycle

    def shutdown(self) -> None:
        with self._lock:
            if self._shutdown:
                return
            self._shutdown = True
            generation = self._generation
            active = self._active_session
            if generation is None:
                self._active_session = None
                return

            abort_requested = active is not None and not generation.terminal and generation.process.poll() is None
            if abort_requested:
                try:
                    self._enqueue_locked(generation, {
                        "command": "abort_session",
                        "session_id": active.session_id,
                    })
                except FunasrResidentUnavailableError:
                    abort_requested = False

        if abort_requested and active is not None:
            if not active._aborted_event.wait(SESSION_ABORT_TIMEOUT_S):
                active._fail("FunASR resident worker did not acknowledge session abort during shutdown")
                self._recycle_unresponsive_generation(generation, active)
                self._join_and_reap(generation)
                return

        with self._lock:
            if self._active_session is active:
                self._active_session = None
            if active is not None:
                active._fail("FunASR resident worker shut down")
            if generation.terminal or generation.process.poll() is not None:
                return
            generation.terminal = True
            try:
                generation.write_queue.put_nowait({"command": "shutdown"})
            except queue.Full:
                pass
            try:
                generation.write_queue.put_nowait(None)
            except queue.Full:
                pass
        self._join_and_reap(generation)

    def _ensure_generation_locked(self) -> _WorkerGeneration:
        generation = self._generation
        if generation is not None and not generation.terminal and generation.process.poll() is None:
            return generation
        return self._start_generation_locked(1 if generation is None else generation.number + 1)

    def _start_generation_locked(self, number: int) -> _WorkerGeneration:
        process = self._popen_factory(
            self._command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._environment,
        )
        generation = _WorkerGeneration(
            number=number,
            process=process,
            write_queue=queue.Queue(maxsize=WRITE_QUEUE_MAX_COMMANDS),
        )
        generation.writer = threading.Thread(
            target=self._writer_loop,
            args=(generation,),
            daemon=True,
            name=f"funasr-resident-{self.worker_id}-writer-{number}",
        )
        generation.reader = threading.Thread(
            target=self._reader_loop,
            args=(generation,),
            daemon=True,
            name=f"funasr-resident-{self.worker_id}-reader-{number}",
        )
        generation.stderr_reader = threading.Thread(
            target=self._stderr_loop,
            args=(generation,),
            daemon=True,
            name=f"funasr-resident-{self.worker_id}-stderr-{number}",
        )
        self._generation = generation
        self.process_start_count += 1
        generation.writer.start()
        generation.reader.start()
        generation.stderr_reader.start()
        return generation

    def _enqueue_locked(self, generation: _WorkerGeneration, command: dict[str, Any]) -> None:
        if generation.terminal or generation.process.poll() is not None:
            raise FunasrResidentUnavailableError("FunASR resident worker is not running")
        try:
            generation.write_queue.put_nowait(command)
        except queue.Full as exc:
            raise FunasrResidentUnavailableError("FunASR resident command queue is full") from exc

    def _require_active_generation_locked(
        self,
        session: FunasrResidentSession,
    ) -> _WorkerGeneration:
        if self._active_session is not session:
            raise FunasrResidentUnavailableError("FunASR resident session is no longer active")
        generation = self._generation
        if generation is None or generation.terminal or generation.process.poll() is not None:
            raise FunasrResidentUnavailableError("FunASR resident worker is not running")
        return generation

    def _writer_loop(self, generation: _WorkerGeneration) -> None:
        process = generation.process
        try:
            while True:
                command = generation.write_queue.get()
                if command is None:
                    return
                payload = (json.dumps(command, ensure_ascii=False) + "\n").encode("utf-8")
                process.stdin.write(payload)
                process.stdin.flush()
        except Exception:
            self._handle_writer_failure(generation)

    def _handle_writer_failure(self, generation: _WorkerGeneration) -> None:
        active: FunasrResidentSession | None = None
        with self._lock:
            if self._generation is not generation or generation.terminal:
                return
            generation.terminal = True
            self._last_error = "worker_stdin_write_failed"
            active = self._active_session
            self._active_session = None
            try:
                generation.write_queue.put_nowait(None)
            except queue.Full:
                pass
        if active is not None:
            active._fail("FunASR resident worker stdin write failed")
        self._terminate_process(generation.process)

    def _reader_loop(self, generation: _WorkerGeneration) -> None:
        process = generation.process
        try:
            for raw_line in process.stdout:
                if isinstance(raw_line, bytes):
                    raw_line = raw_line.decode("utf-8")
                try:
                    event = json.loads(raw_line)
                except (TypeError, json.JSONDecodeError):
                    continue
                self._dispatch_event(generation, event)
        except Exception:
            pass
        exit_code = process.poll()
        if exit_code is None:
            try:
                exit_code = process.wait(timeout=0.1)
            except Exception:
                exit_code = -1
        self._handle_process_exit(generation, int(exit_code))

    def _stderr_loop(self, generation: _WorkerGeneration) -> None:
        try:
            for raw_line in generation.process.stderr:
                if isinstance(raw_line, bytes):
                    line = raw_line.decode("utf-8").rstrip()
                else:
                    line = str(raw_line).rstrip()
                if line:
                    generation.stderr_lines.append(line)
                    if len(generation.stderr_lines) > 100:
                        del generation.stderr_lines[:-100]
        except Exception:
            return

    def _dispatch_event(self, generation: _WorkerGeneration, event: dict[str, Any]) -> None:
        event_type = str(event.get("event_type") or "")
        with self._lock:
            if self._generation is not generation or generation.terminal:
                return
            if event_type == "ready" and not event.get("session_id"):
                generation.ready_at_monotonic = time.monotonic()
                generation.ready_event.set()
                return
            session = self._active_session
            event_session_id = str(event.get("session_id") or "")
            if session is None or event_session_id != session.session_id:
                return
        session._receive(event)

    def _handle_process_exit(self, generation: _WorkerGeneration, exit_code: int) -> None:
        with self._lock:
            if self._generation is not generation or generation.terminal:
                return
            generation.terminal = True
            generation.exit_code = exit_code
            generation.ready_event.set()
            self._last_exit_code = exit_code
            self._last_error = f"worker_exited_with_code_{exit_code}"
            try:
                generation.write_queue.put_nowait(None)
            except queue.Full:
                pass
            active = self._active_session
            self._active_session = None
            if active is not None:
                stderr_tail = " | ".join(generation.stderr_lines[-3:])
                detail = f"FunASR resident worker exited with code {exit_code}"
                if stderr_tail:
                    detail += f": {stderr_tail}"
                active._fail(detail)
            if self._shutdown or self._automatic_restart_used:
                return
            self._automatic_restart_used = True
            try:
                self._start_generation_locked(generation.number + 1)
            except Exception:
                return

    def _recycle_unresponsive_generation(
        self,
        generation: _WorkerGeneration,
        session: FunasrResidentSession,
    ) -> None:
        with self._lock:
            if self._generation is not generation:
                return
            generation.terminal = True
            try:
                generation.write_queue.put_nowait(None)
            except queue.Full:
                pass
            if self._active_session is session:
                self._active_session = None
            self._terminate_process(generation.process)
            # Leave the dead generation attached to this slot. The next
            # explicit create_session call starts a replacement lazily; abort
            # itself must not create a second process behind the user's back.

    def _join_and_reap(self, generation: _WorkerGeneration) -> None:
        writer = generation.writer
        if writer is not None:
            writer.join(timeout=PROCESS_WAIT_TIMEOUT_S)
        try:
            generation.process.wait(timeout=PROCESS_WAIT_TIMEOUT_S)
        except Exception:
            self._terminate_process(generation.process)
        for thread in (generation.reader, generation.stderr_reader):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=1.0)

    @staticmethod
    def _terminate_process(process: Any) -> None:
        try:
            process.kill()
        except Exception:
            pass
        try:
            process.wait(timeout=PROCESS_WAIT_TIMEOUT_S)
        except Exception:
            pass

    def _is_idle(self) -> bool:
        with self._lock:
            return not self._shutdown and self._active_session is None
