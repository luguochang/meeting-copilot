from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Callable, Iterator

from ..application_schema import bootstrap_application_schema
from ..storage_governance import ensure_private_directory, harden_private_file, harden_sqlite_files
from .constants import INTELLIGENCE_DEBOUNCE_MS


class ConnectionMixin:
    def __init__(
        self,
        database_path: str | Path,
        *,
        semantic_projection_mode: str = "legacy",
        projection_clock_ms: Callable[[], int] | None = None,
        intelligence_debounce_ms: int | None = None,
    ) -> None:
        normalized_semantic_projection_mode = str(semantic_projection_mode or "").strip().lower()
        if normalized_semantic_projection_mode not in {"legacy", "llm_first"}:
            raise ValueError("semantic_projection_mode must be legacy or llm_first")
        self.semantic_projection_mode = normalized_semantic_projection_mode
        resolved_intelligence_debounce_ms = (
            INTELLIGENCE_DEBOUNCE_MS
            if intelligence_debounce_ms is None
            else int(intelligence_debounce_ms)
        )
        if not 0 <= resolved_intelligence_debounce_ms <= INTELLIGENCE_DEBOUNCE_MS:
            raise ValueError(
                "intelligence_debounce_ms must be between 0 and "
                f"{INTELLIGENCE_DEBOUNCE_MS}"
            )
        self.intelligence_debounce_ms = resolved_intelligence_debounce_ms
        self._projection_clock_ms = projection_clock_ms
        self.database_path = Path(database_path).expanduser().resolve()
        ensure_private_directory(self.database_path.parent)
        self._lock = RLock()
        self._closed = False
        bootstrap_application_schema(self.database_path)
        harden_private_file(self.database_path)
        self._conn = sqlite3.connect(
            str(self.database_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA busy_timeout=30000")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            harden_sqlite_files(self.database_path)
            self._migrate_pinned_ask_notes()
            self._migrate_source_less_replay_duplicates()
            self._migrate_semantic_paragraph_projection()
        except BaseException:
            self._conn.close()
            self._closed = True
            raise

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._conn.close()
            self._closed = True

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        with self._lock:
            if self._closed:
                raise RuntimeError("V2Persistence is closed")
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            try:
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
