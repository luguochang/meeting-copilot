"""Worker queue management, bounded drain and process shutdown."""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..degradation_controller import LEVEL_HEAVY, get_degradation_controller
from .constants import (
    SIDECAR_GRACEFUL_DRAIN_AUDIO_FACTOR,
    SIDECAR_GRACEFUL_DRAIN_MARGIN_S,
    SIDECAR_GRACEFUL_DRAIN_MAX_S,
    SIDECAR_PROCESS_WAIT_TIMEOUT_S,
    SIDECAR_READER_DRAIN_TIMEOUT_S,
    SIDECAR_THREAD_JOIN_TIMEOUT_S,
    _log,
)
from .protocols import AsrSidecarUnavailableError


@dataclass
class _SidecarGeneration:
    number: int
    proc: Any
    write_q: "queue.Queue[bytes | None]"
    stderr_lines: list[str]
    start_time: float
    ready_time: float | None = None
    ready_event: threading.Event = field(default_factory=threading.Event)
    stderr_reader: threading.Thread | None = None
    reader: threading.Thread | None = None
    writer: threading.Thread | None = None
    watchdog: threading.Thread | None = None
    terminal: bool = False
    accepting_audio: bool = True
    accepting_events: bool = True
    audio_chunks_enqueued: int = 0
    audio_bytes_enqueued: int = 0
    audio_chunks_written: int = 0
    audio_bytes_written: int = 0
    max_write_queue_depth: int = 0


def _mark_generation_terminal_locked(generation: _SidecarGeneration) -> None:
    generation.terminal = True
    generation.accepting_audio = False
    generation.accepting_events = False


def _restart_sidecar_generation(
    recognizer: Any,
    generation: _SidecarGeneration,
    exit_code: int,
) -> tuple[bool, Exception | None]:
    """Atomically claim the one restart and replace only the current generation."""
    restart_error: Exception | None = None
    with recognizer._state_lock:
        if exit_code == 0 or recognizer._finalizing or recognizer._generation is not generation:
            return False, None
        _mark_generation_terminal_locked(generation)
        if recognizer._restart_attempted:
            return False, None
        recognizer._restart_attempted = True
        try:
            generation.write_q.put_nowait(None)
        except queue.Full:
            pass
        try:
            replacement = recognizer._new_generation_locked(generation.number + 1)
            recognizer._activate_generation_locked(replacement)
        except Exception as exc:
            restart_error = exc
    return True, restart_error


def _mark_clean_sidecar_exit(recognizer: Any, generation: _SidecarGeneration) -> None:
    with recognizer._state_lock:
        if recognizer._generation is generation:
            _mark_generation_terminal_locked(generation)


def _enqueue_sidecar_audio(recognizer: Any, pcm: bytes) -> None:
    with recognizer._state_lock:
        generation = recognizer._generation
        if recognizer._finalizing or generation.terminal or not generation.accepting_audio:
            raise AsrSidecarUnavailableError("ASR sidecar is not accepting audio")
        try:
            generation.write_q.put_nowait(pcm)
            generation.audio_chunks_enqueued += 1
            generation.audio_bytes_enqueued += len(pcm)
            generation.max_write_queue_depth = max(
                generation.max_write_queue_depth,
                generation.write_q.qsize(),
            )
        except queue.Full as exc:
            raise AsrSidecarUnavailableError("ASR sidecar audio queue is full") from exc


def _record_sidecar_audio_written(generation: _SidecarGeneration, pcm: bytes) -> None:
    generation.audio_chunks_written += 1
    generation.audio_bytes_written += len(pcm)


def _close_sidecar_pipe(pipe: Any) -> None:
    try:
        pipe.close()
    except Exception:
        pass


def _kill_sidecar_process(proc: Any) -> None:
    try:
        if proc.poll() is not None:
            return
    except Exception:
        # Test doubles and unusual process wrappers may not expose poll().
        pass
    try:
        proc.kill()
    except Exception:
        pass


def _wait_and_reap_sidecar_process(proc: Any, *, timeout_s: float | None = None) -> None:
    wait_timeout_s = SIDECAR_PROCESS_WAIT_TIMEOUT_S if timeout_s is None else timeout_s
    try:
        proc.wait(timeout=wait_timeout_s)
        return
    except Exception:
        _kill_sidecar_process(proc)
    try:
        proc.wait(timeout=SIDECAR_PROCESS_WAIT_TIMEOUT_S)
    except Exception:
        pass


def _join_sidecar_thread(thread: threading.Thread | None, timeout: float | None = None) -> bool:
    if thread is None:
        return True
    thread.join(timeout=SIDECAR_THREAD_JOIN_TIMEOUT_S if timeout is None else timeout)
    return not thread.is_alive()


def _sidecar_graceful_drain_timeout_s(recognizer: Any) -> float:
    """Give burst-fed local ASR enough time to consume stdin and emit final."""
    chunk_count = max(0, int(getattr(recognizer, "_seq", 0) or 0))
    if chunk_count <= 1:
        return SIDECAR_PROCESS_WAIT_TIMEOUT_S
    estimated_audio_s = chunk_count * 0.3
    return min(
        SIDECAR_GRACEFUL_DRAIN_MAX_S,
        max(
            SIDECAR_PROCESS_WAIT_TIMEOUT_S,
            SIDECAR_GRACEFUL_DRAIN_MARGIN_S + estimated_audio_s * SIDECAR_GRACEFUL_DRAIN_AUDIO_FACTOR,
        ),
    )


def _wait_for_sidecar_reader_drain(
    recognizer: Any,
    generation: _SidecarGeneration,
    *,
    timeout_s: float | None = None,
) -> bool:
    """Wait briefly for stdout finals; timeout returns safely with only queued events."""
    reader = generation.reader
    if reader is None:
        return True
    drain_timeout_s = (
        SIDECAR_READER_DRAIN_TIMEOUT_S
        if timeout_s is None
        else max(0.0, min(SIDECAR_READER_DRAIN_TIMEOUT_S, timeout_s))
    )
    reader.join(timeout=drain_timeout_s)
    if not reader.is_alive():
        return True
    reason = f"asr_sidecar_reader_drain_timeout: generation={generation.number}"
    _log.error(
        "asr.sidecar.reader_drain_timeout",
        session_id=recognizer.session_id,
        provider=recognizer.provider,
        generation=generation.number,
        timeout_s=drain_timeout_s,
    )
    try:
        get_degradation_controller().set_level(LEVEL_HEAVY, reason)
    except Exception:
        pass
    with recognizer._state_lock:
        _mark_generation_terminal_locked(generation)
    _kill_sidecar_process(generation.proc)
    _close_sidecar_pipe(getattr(generation.proc, "stdout", None))
    _close_sidecar_pipe(getattr(generation.proc, "stderr", None))
    _wait_and_reap_sidecar_process(generation.proc)
    _join_sidecar_thread(reader)
    _join_sidecar_thread(generation.stderr_reader)
    return False


def _claim_sidecar_shutdown(recognizer: Any, *, abort: bool) -> _SidecarGeneration | None:
    with recognizer._state_lock:
        if recognizer._shutdown_started:
            return None
        recognizer._shutdown_started = True
        recognizer._finalizing = True
        generation = recognizer._generation
        generation.accepting_audio = False
        if abort:
            generation.terminal = True
            generation.accepting_events = False
        return generation


def _remaining_sidecar_shutdown_s(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _stop_sidecar_writer(
    recognizer: Any, generation: _SidecarGeneration, writer: threading.Thread | None,
    *, abort: bool, deadline: float,
) -> tuple[float, float, bool]:
    proc = generation.proc
    sentinel_started_at = time.monotonic()
    try:
        if abort:
            generation.write_q.put_nowait(None)
        else:
            generation.write_q.put(
                None,
                timeout=_remaining_sidecar_shutdown_s(deadline),
            )
    except queue.Full:
        pass
    sentinel_ms = round((time.monotonic() - sentinel_started_at) * 1_000, 2)

    writer_started_at = time.monotonic()
    if abort:
        _kill_sidecar_process(proc)
        writer_stopped = _join_sidecar_thread(
            writer,
            _remaining_sidecar_shutdown_s(deadline),
        )
    else:
        writer_stopped = _join_sidecar_thread(
            writer,
            _remaining_sidecar_shutdown_s(deadline),
        )
        if not writer_stopped:
            _kill_sidecar_process(proc)
            writer_stopped = _join_sidecar_thread(writer)
    writer_drain_ms = round((time.monotonic() - writer_started_at) * 1_000, 2)

    if writer_stopped:
        _close_sidecar_pipe(getattr(proc, "stdin", None))
    else:
        _log.error(
            "asr.sidecar.writer_shutdown_timeout",
            session_id=recognizer.session_id,
            provider=recognizer.provider,
            generation=generation.number,
        )
    return sentinel_ms, writer_drain_ms, writer_stopped


def _drain_sidecar_process(
    recognizer: Any, generation: _SidecarGeneration, *, abort: bool, deadline: float,
) -> tuple[float, float]:
    proc = generation.proc
    process_started_at = time.monotonic()
    _wait_and_reap_sidecar_process(
        proc,
        timeout_s=_remaining_sidecar_shutdown_s(deadline),
    )
    process_wait_ms = round((time.monotonic() - process_started_at) * 1_000, 2)
    reader_started_at = time.monotonic()
    if abort:
        _close_sidecar_pipe(getattr(proc, "stdout", None))
        _close_sidecar_pipe(getattr(proc, "stderr", None))
        _join_sidecar_thread(
            generation.reader,
            _remaining_sidecar_shutdown_s(deadline),
        )
    else:
        _wait_for_sidecar_reader_drain(
            recognizer,
            generation,
            timeout_s=_remaining_sidecar_shutdown_s(deadline),
        )
    reader_drain_ms = round((time.monotonic() - reader_started_at) * 1_000, 2)
    _join_sidecar_thread(
        generation.stderr_reader,
        _remaining_sidecar_shutdown_s(deadline),
    )
    return process_wait_ms, reader_drain_ms


def _shutdown_sidecar_generation(recognizer: Any, generation: _SidecarGeneration, *, abort: bool) -> None:
    writer = generation.writer
    started_at = time.monotonic()
    total_timeout_s = SIDECAR_PROCESS_WAIT_TIMEOUT_S if abort else _sidecar_graceful_drain_timeout_s(recognizer)
    deadline = started_at + total_timeout_s
    write_queue_depth_at_end = generation.write_q.qsize()
    sentinel_ms, writer_drain_ms, writer_stopped = _stop_sidecar_writer(
        recognizer, generation, writer, abort=abort, deadline=deadline,
    )
    process_wait_ms, reader_drain_ms = _drain_sidecar_process(
        recognizer, generation, abort=abort, deadline=deadline,
    )
    total_ms = round((time.monotonic() - started_at) * 1_000, 2)
    diagnostics = {
        "abort": abort,
        "budget_ms": round(total_timeout_s * 1_000, 2),
        "write_queue_depth_at_end": write_queue_depth_at_end,
        "max_write_queue_depth": generation.max_write_queue_depth,
        "audio_chunks_enqueued": generation.audio_chunks_enqueued,
        "audio_chunks_written": generation.audio_chunks_written,
        "audio_bytes_enqueued": generation.audio_bytes_enqueued,
        "audio_bytes_written": generation.audio_bytes_written,
        "unprocessed_chunks": max(
            0,
            generation.audio_chunks_enqueued - generation.audio_chunks_written,
        ),
        "sentinel_ms": sentinel_ms,
        "writer_drain_ms": writer_drain_ms,
        "process_wait_ms": process_wait_ms,
        "reader_drain_ms": reader_drain_ms,
        "total_ms": total_ms,
        "deadline_exhausted": time.monotonic() >= deadline,
        "writer_stopped": writer_stopped,
    }
    worker_diagnostics = getattr(recognizer, "worker_diagnostics", None)
    if isinstance(worker_diagnostics, dict) and worker_diagnostics:
        diagnostics["worker"] = dict(worker_diagnostics)
    recognizer.shutdown_diagnostics = diagnostics
    _log.info(
        "asr.sidecar.shutdown",
        session_id=recognizer.session_id,
        provider=recognizer.provider,
        generation=generation.number,
        **diagnostics,
    )
    with recognizer._state_lock:
        _mark_generation_terminal_locked(generation)
        recognizer._shutdown_complete = True
