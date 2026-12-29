from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Sequence

WRITE_QUEUE_MAX_COMMANDS = 256
WRITE_QUEUE_CONTROL_RESERVE = 4
WRITE_QUEUE_MAX_AUDIO_COMMANDS = WRITE_QUEUE_MAX_COMMANDS - WRITE_QUEUE_CONTROL_RESERVE
PROCESS_WAIT_TIMEOUT_S = 5.0
SESSION_ABORT_TIMEOUT_S = 2.0
SESSION_FINALIZE_MAX_TIMEOUT_S = 30.0
FUNASR_BOUNDARY_ACK_TIMEOUT_S = 1.25
DEFAULT_RESIDENT_WORKER_COUNT = 2
MAX_RESIDENT_WORKER_COUNT = 2
MAX_SESSION_HOTWORDS = 50
MAX_SESSION_HOTWORD_CHARACTERS = 64
MAX_BOUNDARY_DIAGNOSTICS = 128
FUNASR_CONFIDENCE_SOURCE_REPORTED = "funasr_worker_reported_score"
FUNASR_CONFIDENCE_SOURCE_UNAVAILABLE = "funasr_worker_no_score"


class FunasrResidentBusyError(RuntimeError):
    """Raised when all bounded resident workers already own a session."""


class FunasrResidentUnavailableError(RuntimeError):
    """Raised when the resident worker cannot safely accept more audio."""


class FunasrResidentBoundaryTimeoutError(FunasrResidentUnavailableError):
    """Raised when a worker does not acknowledge an utterance boundary in time."""


@dataclass
class _WorkerGeneration:
    number: int
    process: Any
    write_queue: "queue.Queue[dict[str, Any] | None]"
    ready_event: threading.Event = field(default_factory=threading.Event)
    terminal: bool = False
    writer: threading.Thread | None = None
    reader: threading.Thread | None = None
    stderr_reader: threading.Thread | None = None
    stderr_lines: list[str] = field(default_factory=list)
    started_at_monotonic: float = field(default_factory=time.monotonic)
    ready_at_monotonic: float | None = None
    exit_code: int | None = None


@dataclass
class _BoundaryAttempt:
    """State for one enqueued boundary command.

    A timeout is only a caller-side wait expiry.  The worker may still be
    draining the command, so the attempt must remain addressable until its
    matching ACK (or a terminal worker failure) arrives.  Keeping this state
    separate from the bounded ACK cache prevents a retry from accidentally
    issuing a second command for the same boundary token.
    """

    waiter: threading.Event
    enqueued_at_monotonic: float | None = None
    command_enqueued: bool = False
    timed_out_count: int = 0
    acknowledged_at_monotonic: float | None = None
    consumed_at_monotonic: float | None = None
    ack_event_sequence: int | None = None


def _normalize_session_hotwords(values: Sequence[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)) or len(values) > MAX_SESSION_HOTWORDS:
        raise ValueError("session hotwords must be a bounded sequence")
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_item in values:
        if not isinstance(raw_item, str):
            raise ValueError("session hotwords must contain strings")
        item = raw_item.strip()
        key = item.casefold()
        if (
            not item
            or len(item) > MAX_SESSION_HOTWORD_CHARACTERS
            or any(ord(character) < 32 for character in item)
        ):
            raise ValueError("session hotword is invalid")
        if key not in seen:
            seen.add(key)
            normalized.append(item)
    return tuple(normalized)
