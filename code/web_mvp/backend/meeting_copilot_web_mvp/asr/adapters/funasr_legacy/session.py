from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .slot import _FunasrResidentWorkerSlot

import math
import queue
import threading
import time
from collections import deque
from typing import Any

from .acks import (
    _begin_boundary,
    _enqueue_boundary,
    _needs_enqueue,
    _receive_boundary,
    _resolve_boundary,
)
from .diagnostics import _BoundaryDiagnostics
from .wire import (
    FUNASR_BOUNDARY_ACK_TIMEOUT_S,
    FUNASR_CONFIDENCE_SOURCE_REPORTED,
    FUNASR_CONFIDENCE_SOURCE_UNAVAILABLE,
    FunasrResidentUnavailableError,
    _BoundaryAttempt,
)


class FunasrResidentSession(_BoundaryDiagnostics):
    """StreamRecognizer-compatible view of one resident-worker session."""

    provider = "funasr_realtime"
    provider_mode = "real"
    is_mock = False
    fallback_used = False
    degradation_reasons: list[str] = []

    def __init__(self, manager: "_FunasrResidentWorkerSlot", session_id: str):
        self._manager = manager
        self.session_id = session_id
        self.worker_id = manager.worker_id
        self._started_at_monotonic = time.monotonic()
        self._events: "queue.Queue[tuple[int, dict[str, Any]]]" = queue.Queue()
        self._deferred_events: "deque[tuple[int, dict[str, Any]]]" = deque()
        self._event_drain_lock = threading.Lock()
        self._receive_sequence = 0
        self._ready_event = threading.Event()
        self._ended_event = threading.Event()
        self._aborted_event = threading.Event()
        self._state_lock = threading.Lock()
        self._terminal = False
        self._finalize_started = False
        self._abort_started = False
        self._error: str | None = None
        self._seq = 0
        self._audio_chunk_attempts = 0
        self._audio_chunks_dropped = 0
        self._preview_bytes_dropped = 0
        # Boundary commands are causal barriers.  Serialize calls on one
        # session so two producers cannot enqueue the same token while the
        # first caller is still waiting for its ACK.  An attempt remains
        # inflight after a timeout: the command may still be in the worker
        # FIFO, and a retry must wait on the same waiter rather than enqueue a
        # duplicate command.
        self._boundary_flush_lock = threading.Lock()
        self._boundary_inflight: dict[str, _BoundaryAttempt] = {}
        # Keep the event map as a small compatibility/debug view.  Events in
        # this map intentionally survive timeout and are removed only after a
        # matching ACK is consumed or enqueue fails.
        self._boundary_waiters: dict[str, threading.Event] = {}
        self._boundary_acks: dict[str, dict[str, Any]] = {}
        self._completed_boundaries: dict[str, None] = {}
        self._boundary_diagnostics: dict[str, dict[str, Any]] = {}
        self.worker_diagnostics: dict[str, Any] = {}
        self.shutdown_diagnostics: dict[str, Any] = {}

    def _receive(self, event: dict[str, Any]) -> None:
        event_type = str(event.get("event_type") or "")
        if event_type == "session_started":
            self._ready_event.set()
            return
        if event_type == "telemetry":
            self.worker_diagnostics = {
                key: value
                for key, value in event.items()
                if key not in {"event_type", "session_id"}
            }
            return
        if event_type == "session_ended":
            self._ended_event.set()
            return
        if event_type == "session_aborted":
            self._aborted_event.set()
            return
        if event_type == "utterance_boundary_complete":
            return _receive_boundary(self, event)
        if event_type == "error":
            self._fail(str(event.get("message") or event.get("error_code") or "resident worker error"))
            return
        if event_type in {"partial", "final"}:
            with self._state_lock:
                self._receive_sequence += 1
                event_sequence = self._receive_sequence
            self._events.put((event_sequence, event))

    def _fail(self, message: str) -> None:
        with self._state_lock:
            if self._error is None:
                self._error = message
            self._terminal = True
            for boundary_id, attempt in self._boundary_inflight.items():
                if boundary_id not in self._boundary_acks:
                    diagnostic = self._get_boundary_diagnostic_locked(boundary_id)
                    diagnostic["status"] = "failed"
                    diagnostic["timeout_count"] = attempt.timed_out_count
                    self._refresh_boundary_latency_locked(diagnostic, attempt)
                attempt.waiter.set()
        self._ready_event.set()
        self._ended_event.set()
        self._aborted_event.set()

    def _raise_if_failed(self) -> None:
        with self._state_lock:
            error = self._error
        if error:
            raise FunasrResidentUnavailableError(error)

    def wait_ready(self, timeout: float | None = None) -> bool:
        if not self._ready_event.wait(timeout):
            return False
        with self._state_lock:
            return self._error is None and not self._terminal

    def recognize_chunk(self, pcm: bytes) -> list[dict[str, Any]]:
        self._raise_if_failed()
        with self._state_lock:
            if self._terminal or self._finalize_started or self._abort_started:
                raise FunasrResidentUnavailableError("FunASR resident session is closed")
            self._audio_chunk_attempts += 1
            sequence = self._audio_chunk_attempts
        accepted = self._manager.send_audio(self, pcm)
        with self._state_lock:
            if accepted:
                self._seq += 1
            else:
                self._audio_chunks_dropped += 1
                self._preview_bytes_dropped += len(pcm)
        events = self._drain_events()
        if events:
            return events
        return [{
            "event_type": "partial",
            "segment_id": f"stream_seg_{self.session_id}",
            "text": "",
            "start_ms": (sequence - 1) * 300,
            "end_ms": sequence * 300,
            "confidence": None,
            "confidence_source": FUNASR_CONFIDENCE_SOURCE_UNAVAILABLE,
        }]

    def flush_utterance(
        self,
        boundary_id: str,
        timeout: float = FUNASR_BOUNDARY_ACK_TIMEOUT_S,
    ) -> list[dict[str, Any]]:
        """Drain one worker utterance and wait for its causal boundary ACK.

        The worker emits any residual incremental partial before the ACK. A
        timeout is fail-closed: no text is promoted. The same attempt remains
        addressable for a bounded late-ACK wait over the retained PCM.
        """

        return self._wait_for_utterance_boundary(
            boundary_id, timeout, enqueue_if_missing=True
        )

    def wait_for_utterance_boundary(
        self,
        boundary_id: str,
        timeout: float = FUNASR_BOUNDARY_ACK_TIMEOUT_S,
    ) -> list[dict[str, Any]]:
        """Consume an existing boundary ACK without issuing any worker command.

        Recovery must never reset the streaming cache by enqueueing a fresh
        flush. A missing/stale token therefore fails instead of starting work.
        """

        return self._wait_for_utterance_boundary(
            boundary_id, timeout, enqueue_if_missing=False
        )

    def _wait_for_utterance_boundary(
        self,
        boundary_id: str,
        timeout: float,
        *,
        enqueue_if_missing: bool,
    ) -> list[dict[str, Any]]:

        if (
            not isinstance(boundary_id, str)
            or not boundary_id
            or len(boundary_id) > 192
            or any(ord(character) < 33 or ord(character) > 126 for character in boundary_id)
        ):
            raise ValueError("boundary_id must be printable ASCII and <= 192 characters")
        try:
            timeout_s = float(timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout must be a positive number") from exc
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout must be a finite positive number")
        timeout_s = max(0.001, timeout_s)

        # The lock covers the enqueue/wait/consume sequence.  It is separate
        # from ``_state_lock`` so the reader thread can deliver the ACK while
        # this call is blocked.  A second caller therefore waits for the first
        # attempt and observes the completed token instead of issuing a second
        # flush concurrently.
        with self._boundary_flush_lock:
            pending = _begin_boundary(self, boundary_id, enqueue_if_missing)
            if pending is None:
                return []
            attempt, waiter, already_acknowledged = pending

            should_enqueue = _needs_enqueue(already_acknowledged, attempt, enqueue_if_missing)

            if should_enqueue:
                _enqueue_boundary(self, boundary_id, attempt)

            if not already_acknowledged:
                waiter.wait(timeout_s)

            return _resolve_boundary(self, boundary_id, attempt, waiter)

    def finalize(self) -> list[dict[str, Any]]:
        with self._state_lock:
            if self._finalize_started or self._abort_started:
                return []
            self._finalize_started = True
        started_at = time.monotonic()
        self._manager.end_session(self)
        self._raise_if_failed()
        events = self._drain_events()
        if not events:
            events.append({
                "event_type": "final",
                "segment_id": f"stream_seg_{self.session_id}",
                "text": "",
                "confidence": None,
                "confidence_source": FUNASR_CONFIDENCE_SOURCE_UNAVAILABLE,
            })
        with self._state_lock:
            self._terminal = True
        self.shutdown_diagnostics = {
            "abort": False,
            "process_reused": True,
            "audio_chunks_enqueued": self._seq,
            "audio_chunks_attempted": self._audio_chunk_attempts,
            "audio_chunks_dropped": self._audio_chunks_dropped,
            "preview_bytes_dropped": self._preview_bytes_dropped,
            "total_ms": round((time.monotonic() - started_at) * 1_000, 2),
            "boundary_diagnostics": self._snapshot_boundary_diagnostics(),
            **({"worker": dict(self.worker_diagnostics)} if self.worker_diagnostics else {}),
        }
        return events

    def abort(self) -> None:
        with self._state_lock:
            if self._abort_started or self._finalize_started:
                return
            self._abort_started = True
        started_at = time.monotonic()
        abort_error: Exception | None = None
        process_reused = False
        try:
            process_reused = self._manager.abort_session(self)
        except Exception as exc:  # cleanup remains terminal even if transport fails
            abort_error = exc
        finally:
            with self._state_lock:
                self._terminal = True
            self.shutdown_diagnostics = {
                "abort": True,
                "process_reused": abort_error is None and process_reused,
                "audio_chunks_enqueued": self._seq,
                "audio_chunks_attempted": self._audio_chunk_attempts,
                "audio_chunks_dropped": self._audio_chunks_dropped,
                "preview_bytes_dropped": self._preview_bytes_dropped,
                "total_ms": round((time.monotonic() - started_at) * 1_000, 2),
                "boundary_diagnostics": self._snapshot_boundary_diagnostics(),
                **(
                    {"abort_error": type(abort_error).__name__}
                    if abort_error is not None
                    else {}
                ),
            }

    def _drain_events(self, *, max_sequence: int | None = None) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        with self._event_drain_lock:
            while True:
                if self._deferred_events:
                    event_sequence, raw_event = self._deferred_events.popleft()
                else:
                    try:
                        event_sequence, raw_event = self._events.get_nowait()
                    except queue.Empty:
                        return events
                if max_sequence is not None and event_sequence >= max_sequence:
                    self._deferred_events.appendleft((event_sequence, raw_event))
                    return events
                event = dict(raw_event)
                raw_segment_id = str(event.get("segment_id") or "").strip()
                if raw_segment_id.startswith(f"{self.session_id}_"):
                    segment_id = raw_segment_id
                elif raw_segment_id:
                    segment_id = f"{self.session_id}_{raw_segment_id}"
                else:
                    segment_id = f"stream_seg_{self.session_id}"
                event["segment_id"] = segment_id
                if event.get("confidence") is None:
                    event["confidence"] = None
                    event.setdefault(
                        "confidence_source",
                        FUNASR_CONFIDENCE_SOURCE_UNAVAILABLE,
                    )
                else:
                    event.setdefault(
                        "confidence_source",
                        FUNASR_CONFIDENCE_SOURCE_REPORTED,
                    )
                events.append(event)
