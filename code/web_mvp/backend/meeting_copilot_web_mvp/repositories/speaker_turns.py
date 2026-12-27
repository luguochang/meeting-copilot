from __future__ import annotations

import sqlite3
from typing import Any, Mapping

from .projection_utils import _json_dump
from .validation import _required, _validated_speaker_confidence, _validated_speaker_id


class SpeakerTurnMixin:
    def _ensure_meeting_speaker_locked(
        self,
        *,
        meeting_id: str,
        speaker_id: str,
        now_ms: int,
    ) -> sqlite3.Row:
        existing = self._conn.execute(
            "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
            (meeting_id, speaker_id),
        ).fetchone()
        if existing is not None:
            return existing
        ordinal = int(
            self._conn.execute(
                "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM meeting_speakers WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()[0]
        )
        self._conn.execute(
            "INSERT INTO meeting_speakers ("
            "meeting_id, speaker_id, speaker_label, label_source, label_locked, ordinal, "
            "created_at_ms, updated_at_ms"
            ") VALUES (?, ?, ?, 'auto', 0, ?, ?, ?)",
            (meeting_id, speaker_id, f"Speaker {ordinal}", ordinal, now_ms, now_ms),
        )
        row = self._conn.execute(
            "SELECT * FROM meeting_speakers WHERE meeting_id = ? AND speaker_id = ?",
            (meeting_id, speaker_id),
        ).fetchone()
        if row is None:
            raise RuntimeError("speaker mapping insert did not produce a durable row")
        return row

    def create_or_update_speaker_run(
        self,
        *,
        meeting_id: str,
        run_id: str,
        source: str,
        model: str,
        status: str = "running",
        metadata: Mapping[str, Any] | None = None,
        now_ms: int,
        completed_at_ms: int | None = None,
    ) -> dict[str, Any]:
        """Create one diarization run or update its lifecycle state idempotently."""

        meeting_id = _required(meeting_id, "meeting_id")
        run_id = _required(run_id, "run_id")
        source = _required(source, "source")
        model = _required(model, "model")
        status = str(status or "").strip().lower()
        if status not in {"pending", "running", "completed", "failed"}:
            raise ValueError("speaker run status must be pending, running, completed, or failed")
        if metadata is not None and not isinstance(metadata, Mapping):
            raise ValueError("speaker run metadata must be an object")
        metadata_json = _json_dump(dict(metadata or {}))
        now_ms = max(0, int(now_ms))
        normalized_completed_at_ms = (
            max(0, int(completed_at_ms)) if completed_at_ms is not None else now_ms if status == "completed" else None
        )
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            existing = self._conn.execute(
                "SELECT * FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
                (meeting_id, run_id),
            ).fetchone()
            self._persist_speaker_run_locked(
                existing, meeting_id, run_id, source, model, status, metadata_json, now_ms,
                normalized_completed_at_ms,
            )
            row = self._conn.execute(
                "SELECT * FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
                (meeting_id, run_id),
            ).fetchone()
        return self._speaker_run_dict(row)

    def _persist_speaker_run_locked(
        self, existing, meeting_id, run_id, source, model, status, metadata_json, now_ms,
        normalized_completed_at_ms,
    ):
        if existing is None:
            self._conn.execute(
                "INSERT INTO speaker_runs ("
                "meeting_id, run_id, source, model, status, metadata_json, created_at_ms, "
                "updated_at_ms, completed_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    meeting_id,
                    run_id,
                    source,
                    model,
                    status,
                    metadata_json,
                    now_ms,
                    now_ms,
                    normalized_completed_at_ms,
                ),
            )
        else:
            identity = {
                "source": source,
                "model": model,
                "metadata_json": metadata_json,
            }
            conflicts = {
                key: (existing[key], value)
                for key, value in identity.items()
                if existing[key] != value
            }
            if conflicts:
                raise ValueError(f"speaker run was retried with conflicting fields: {conflicts}")
            if existing["status"] != status or existing["completed_at_ms"] != normalized_completed_at_ms:
                self._conn.execute(
                    "UPDATE speaker_runs SET status = ?, completed_at_ms = ?, "
                    "updated_at_ms = MAX(updated_at_ms, ?) WHERE meeting_id = ? AND run_id = ?",
                    (status, normalized_completed_at_ms, now_ms, meeting_id, run_id),
                )

    def upsert_speaker_run(self, **kwargs: Any) -> dict[str, Any]:
        """Compatibility spelling for callers that use upsert terminology."""

        return self.create_or_update_speaker_run(**kwargs)

    def append_speaker_turn(
        self,
        *,
        meeting_id: str,
        run_id: str,
        turn_id: str,
        start_ms: int,
        end_ms: int,
        cluster_label: str | None = None,
        speaker_id: str | None = None,
        confidence: float | None = None,
        is_stable: bool = True,
        window_ids: list[str] | tuple[str, ...] | None = None,
        now_ms: int,
    ) -> dict[str, Any]:
        """Append one immutable diarization turn, accepting exact replays."""

        meeting_id = _required(meeting_id, "meeting_id")
        run_id = _required(run_id, "run_id")
        turn_id = _required(turn_id, "turn_id")
        start_ms = max(0, int(start_ms))
        end_ms = int(end_ms)
        if end_ms <= start_ms:
            raise ValueError("speaker turn end_ms must be greater than start_ms")
        if not isinstance(is_stable, bool):
            raise ValueError("speaker turn is_stable must be a boolean")
        normalized_cluster_label = (
            " ".join(str(cluster_label).split()) if cluster_label is not None else None
        )
        if normalized_cluster_label == "":
            normalized_cluster_label = None
        normalized_speaker_id = _validated_speaker_id(speaker_id)
        normalized_confidence = _validated_speaker_confidence(
            confidence,
            speaker_id=normalized_speaker_id,
        )
        normalized_window_ids = [
            _required(window_id, "window_id") for window_id in tuple(window_ids or ())
        ]
        window_ids_json = _json_dump(normalized_window_ids)
        now_ms = max(0, int(now_ms))
        row = self._persist_speaker_turn(
            meeting_id, run_id, normalized_speaker_id, now_ms, turn_id, start_ms, end_ms,
            normalized_cluster_label, normalized_confidence, is_stable, window_ids_json,
        )
        return self._speaker_turn_dict(row)

    def _insert_or_check_speaker_turn_locked(
        self, existing, meeting_id, run_id, turn_id, start_ms, end_ms, normalized_cluster_label,
        normalized_speaker_id, normalized_confidence, is_stable, window_ids_json, now_ms,
    ):
        if existing is None:
            self._conn.execute(
                "INSERT INTO speaker_turns ("
                "meeting_id, run_id, turn_id, start_ms, end_ms, cluster_label, speaker_id, "
                "confidence, is_stable, window_ids_json, created_at_ms, updated_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    meeting_id,
                    run_id,
                    turn_id,
                    start_ms,
                    end_ms,
                    normalized_cluster_label,
                    normalized_speaker_id,
                    normalized_confidence,
                    int(is_stable),
                    window_ids_json,
                    now_ms,
                    now_ms,
                ),
            )
        else:
            identity = {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "cluster_label": normalized_cluster_label,
                "speaker_id": normalized_speaker_id,
                "confidence": normalized_confidence,
                "is_stable": int(is_stable),
                "window_ids_json": window_ids_json,
            }
            conflicts = {
                key: (existing[key], value)
                for key, value in identity.items()
                if existing[key] != value
            }
            if conflicts:
                raise ValueError(f"speaker turn was retried with conflicting fields: {conflicts}")

    def _persist_speaker_turn(
        self, meeting_id, run_id, normalized_speaker_id, now_ms, turn_id, start_ms, end_ms,
        normalized_cluster_label, normalized_confidence, is_stable, window_ids_json,
    ):
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute(
                "SELECT 1 FROM speaker_runs WHERE meeting_id = ? AND run_id = ?",
                (meeting_id, run_id),
            ).fetchone() is None:
                raise KeyError(f"speaker run not found: {meeting_id}/{run_id}")
            if normalized_speaker_id is not None:
                self._ensure_meeting_speaker_locked(
                    meeting_id=meeting_id,
                    speaker_id=normalized_speaker_id,
                    now_ms=now_ms,
                )
            existing = self._conn.execute(
                "SELECT * FROM speaker_turns WHERE meeting_id = ? AND run_id = ? AND turn_id = ?",
                (meeting_id, run_id, turn_id),
            ).fetchone()
            self._insert_or_check_speaker_turn_locked(
                existing, meeting_id, run_id, turn_id, start_ms, end_ms, normalized_cluster_label,
                normalized_speaker_id, normalized_confidence, is_stable, window_ids_json, now_ms,
            )
            row = self._conn.execute(
                "SELECT * FROM speaker_turns WHERE meeting_id = ? AND run_id = ? AND turn_id = ?",
                (meeting_id, run_id, turn_id),
            ).fetchone()
        return row

    def append_turn(self, **kwargs: Any) -> dict[str, Any]:
        """Compatibility spelling for callers that use the shorter turn name."""

        return self.append_speaker_turn(**kwargs)
