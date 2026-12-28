"""Sherpa streaming worker stdin/stdout adapter."""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ..degradation_controller import LEVEL_HEAVY, get_degradation_controller
from .constants import SIDECAR_WRITE_QUEUE_MAX_CHUNKS, _log
from .helpers import _asr_confidence_metadata, _session_scoped_segment_id
from .sidecar_process import (
    _SidecarGeneration,
    _claim_sidecar_shutdown,
    _enqueue_sidecar_audio,
    _mark_clean_sidecar_exit,
    _record_sidecar_audio_written,
    _restart_sidecar_generation,
    _shutdown_sidecar_generation,
)
from .runtime_config import _SHERPA_VENV_PY, _SHERPA_WORKER


class SherpaSidecarRecognizer:
    """Real ASR sidecar: spawns sherpa_stream_worker.py (sherpa 3.11 venv) as a
    subprocess, feeds float32 PCM chunks via stdin, reads JSON ASR events from
    stdout. This bridges the 3.14 web backend to the 3.11 sherpa-onnx runtime."""

    provider = "sherpa_onnx_realtime"
    provider_mode = "real"
    is_mock = False
    fallback_used = False
    degradation_reasons: list[str] = []

    def __init__(self, session_id: str, model_dir: Path, venv_python: Path | None = None):
        self.session_id = session_id
        python = str(venv_python or _SHERPA_VENV_PY)
        self._cmd = [python, str(_SHERPA_WORKER), "--model-dir", str(model_dir)]
        self._model_dir = model_dir
        self._q: "queue.Queue[dict[str, Any]]" = queue.Queue()
        self._seq = 0
        self._state_lock = threading.Lock()
        self._finalizing = False
        self._restart_attempted = False
        self._shutdown_started = False
        self._shutdown_complete = False
        with self._state_lock:
            generation = self._new_generation_locked(1)
            self._activate_generation_locked(generation)
        _log.info("asr.sidecar.start", session_id=session_id, model=str(model_dir))

    def _new_generation_locked(self, number: int) -> _SidecarGeneration:
        proc = subprocess.Popen(
            self._cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return _SidecarGeneration(
            number=number,
            proc=proc,
            write_q=queue.Queue(maxsize=SIDECAR_WRITE_QUEUE_MAX_CHUNKS),
            stderr_lines=[],
            start_time=time.monotonic(),
        )

    def _activate_generation_locked(self, generation: _SidecarGeneration) -> None:
        generation.stderr_reader = threading.Thread(
            target=self._stderr_loop,
            args=(generation,),
            daemon=True,
        )
        generation.reader = threading.Thread(
            target=self._read_loop,
            args=(generation,),
            daemon=True,
        )
        generation.writer = threading.Thread(
            target=self._write_loop,
            args=(generation,),
            daemon=True,
        )
        generation.watchdog = threading.Thread(
            target=self._cold_start_watchdog,
            args=(generation,),
            daemon=True,
        )
        self._generation = generation
        self._proc = generation.proc
        self._write_q = generation.write_q
        self._stderr_lines = generation.stderr_lines
        self._start_time = generation.start_time
        self._ready_time = generation.ready_time
        self._stderr_reader = generation.stderr_reader
        self._reader = generation.reader
        self._writer = generation.writer
        generation.stderr_reader.start()
        generation.reader.start()
        generation.writer.start()
        generation.watchdog.start()

    def _read_loop(self, generation: _SidecarGeneration) -> None:
        proc = generation.proc
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except Exception:
                    continue
                became_ready = False
                with self._state_lock:
                    if self._generation is not generation or not generation.accepting_events:
                        continue
                    self._q.put(event)
                    if generation.ready_time is None:
                        generation.ready_time = time.monotonic()
                        self._ready_time = generation.ready_time
                        became_ready = True
                if became_ready and generation.ready_time is not None:
                    elapsed = generation.ready_time - generation.start_time
                    if elapsed > 15.0:
                        _log.warning(
                            "asr.sidecar.cold_start_slow", session_id=self.session_id, elapsed_s=round(elapsed, 1)
                        )
        except Exception as exc:
            _log.warning("asr.sidecar.read_loop_error", session_id=self.session_id, error=str(exc))
        rc = proc.poll()
        if rc == 0:
            _mark_clean_sidecar_exit(self, generation)
        elif rc is not None:
            self._handle_crash(rc, generation=generation)

    def _stderr_loop(self, generation: _SidecarGeneration) -> None:
        proc = generation.proc
        try:
            for line in proc.stderr:
                line_str = line.decode("utf-8", errors="replace").rstrip()
                if line_str:
                    generation.stderr_lines.append(line_str)
                    _log.debug("asr.sidecar.stderr", session_id=self.session_id, line=line_str)
        except Exception:
            pass

    def _cold_start_watchdog(self, generation: _SidecarGeneration) -> None:
        time.sleep(15.0)
        with self._state_lock:
            timed_out = self._generation is generation and not self._finalizing and generation.ready_time is None
        if timed_out:
            _log.warning("asr.sidecar.cold_start_timeout", session_id=self.session_id, timeout_s=15.0)

    def _handle_crash(self, exit_code: int, *, generation: _SidecarGeneration) -> None:
        handled, restart_error = _restart_sidecar_generation(self, generation, exit_code)
        if not handled:
            return

        stderr_tail = "\n".join(generation.stderr_lines[-20:])
        _log.error(
            "asr.sidecar.crashed",
            session_id=self.session_id,
            exit_code=exit_code,
            stderr=stderr_tail,
        )
        try:
            get_degradation_controller().set_level(LEVEL_HEAVY, f"asr_sidecar_crashed: exit_code={exit_code}")
        except Exception:
            pass
        if restart_error is None:
            _log.info("asr.sidecar.restarted", session_id=self.session_id)
        else:
            _log.error("asr.sidecar.restart_failed", session_id=self.session_id, error=str(restart_error))
            try:
                get_degradation_controller().set_level(LEVEL_HEAVY, f"asr_sidecar_restart_failed: {restart_error}")
            except Exception:
                pass

    def _write_loop(self, generation: _SidecarGeneration) -> None:
        """Writer thread: drains _write_q and writes to stdin (blocking write
        happens here, not in the async event loop). Prevents burst PCM from
        blocking the WebSocket handler while the worker loads the model."""
        proc = generation.proc
        write_q = generation.write_q
        try:
            while True:
                item = write_q.get()
                if item is None:
                    break
                try:
                    proc.stdin.write(item)
                    proc.stdin.flush()
                    _record_sidecar_audio_written(generation, item)
                except Exception:
                    break
        except Exception:
            pass

    def recognize_chunk(self, pcm: bytes) -> list[dict[str, Any]]:
        self._seq += 1
        _enqueue_sidecar_audio(self, pcm)
        events: list[dict[str, Any]] = []
        while not self._q.empty():
            ev = self._q.get_nowait()
            ev["segment_id"] = _session_scoped_segment_id(
                self.session_id,
                ev.get("segment_id"),
                fallback=f"stream_seg_{self.session_id}",
            )
            ev.update(_asr_confidence_metadata(ev))
            events.append(ev)
        if not events:
            events.append(
                {
                    "event_type": "partial",
                    "segment_id": f"stream_seg_{self.session_id}",
                    "text": "",
                    "start_ms": (self._seq - 1) * 300,
                    "end_ms": self._seq * 300,
                    **_asr_confidence_metadata({}),
                }
            )
        return events

    def finalize(self) -> list[dict[str, Any]]:
        generation = _claim_sidecar_shutdown(self, abort=False)
        if generation is None:
            return []
        _shutdown_sidecar_generation(self, generation, abort=False)
        # drain ALL remaining events (multiple finals may arrive during burst streaming)
        events: list[dict[str, Any]] = []
        while not self._q.empty():
            ev = self._q.get_nowait()
            ev["segment_id"] = _session_scoped_segment_id(
                self.session_id,
                ev.get("segment_id"),
                fallback=f"stream_seg_{self.session_id}",
            )
            ev.update(_asr_confidence_metadata(ev))
            events.append(ev)
        if not events:
            events.append(
                {
                    "event_type": "final",
                    "segment_id": f"stream_seg_{self.session_id}",
                    "text": "",
                    **_asr_confidence_metadata({}),
                }
            )
        _log.info("asr.sidecar.end", session_id=self.session_id, events=len(events))
        return events

    def abort(self) -> None:
        generation = _claim_sidecar_shutdown(self, abort=True)
        if generation is None:
            return
        _shutdown_sidecar_generation(self, generation, abort=True)
