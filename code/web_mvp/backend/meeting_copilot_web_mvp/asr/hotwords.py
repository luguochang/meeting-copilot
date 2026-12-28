"""Thread-safe hotword registrations keyed by meeting."""

from __future__ import annotations

import threading

from meeting_copilot_web_mvp.meeting_preparation import normalize_hotwords, normalize_meeting_id

from .constants import MAX_SESSION_HOTWORD_REGISTRATIONS

_SESSION_HOTWORDS: dict[str, tuple[str, ...]] = {}
_SESSION_HOTWORDS_LOCK = threading.RLock()


def set_session_hotwords(session_id: str, hotwords: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """Bind validated local ASR hotwords to one meeting before recognizer start."""

    normalized_session_id = normalize_meeting_id(session_id)
    normalized_hotwords = normalize_hotwords(hotwords)
    with _SESSION_HOTWORDS_LOCK:
        if not normalized_hotwords:
            _SESSION_HOTWORDS.pop(normalized_session_id, None)
            return ()
        _SESSION_HOTWORDS[normalized_session_id] = normalized_hotwords
        while len(_SESSION_HOTWORDS) > MAX_SESSION_HOTWORD_REGISTRATIONS:
            oldest_session_id = next(iter(_SESSION_HOTWORDS))
            if oldest_session_id == normalized_session_id and len(_SESSION_HOTWORDS) > 1:
                oldest_session_id = next(key for key in _SESSION_HOTWORDS if key != normalized_session_id)
            _SESSION_HOTWORDS.pop(oldest_session_id, None)
    return normalized_hotwords


def session_hotwords(session_id: str) -> tuple[str, ...]:
    normalized_session_id = normalize_meeting_id(session_id)
    with _SESSION_HOTWORDS_LOCK:
        return tuple(_SESSION_HOTWORDS.get(normalized_session_id, ()))


def clear_session_hotwords(session_id: str) -> None:
    normalized_session_id = normalize_meeting_id(session_id)
    with _SESSION_HOTWORDS_LOCK:
        _SESSION_HOTWORDS.pop(normalized_session_id, None)
