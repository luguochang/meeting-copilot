from __future__ import annotations

import hashlib
import re
from typing import Any, Mapping

from .constants import DUAL_RECORDING_TRACKS
from .projection_utils import _json_dump
from .validation import _required


class AudioAssetsMixin:
    @staticmethod
    def mixed_recording_identity(
        meeting_id: str,
        sources: list[Mapping[str, Any]],
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        normalized_sources = []
        for source in sorted(sources, key=lambda item: str(item.get("track_id") or item.get("track") or "")):
            track_id = _required(
                str(source.get("track_id") or source.get("track") or ""),
                "source.track_id",
            )
            normalized_sources.append(
                {
                    "track_id": track_id,
                    "source": track_id,
                    "epoch": int(source["epoch"]),
                    "started_at_ms": int(source["started_at_ms"]),
                    "duration_ms": int(source["duration_ms"]),
                    "sample_rate_hz": int(source["sample_rate_hz"]),
                    "output_relative_path": _required(
                        str(source.get("output_relative_path") or ""),
                        "source.output_relative_path",
                    ),
                    "output_sha256": _required(
                        str(source.get("output_sha256") or ""),
                        "source.output_sha256",
                    ),
                }
            )
        if {source["track_id"] for source in normalized_sources} != DUAL_RECORDING_TRACKS:
            raise ValueError("mixed recording requires microphone and system_audio sources")
        source_fingerprint = hashlib.sha256(_json_dump(normalized_sources).encode("utf-8")).hexdigest()
        asset_id = f"mixed_{source_fingerprint[:24]}"
        return {
            "asset_id": asset_id,
            "source_fingerprint": source_fingerprint,
            "sources": normalized_sources,
            "output_relative_path": (f"audio_assets/{meeting_id}/derived/mixed/{asset_id}.wav"),
        }

    def register_mixed_recording_derivation(
        self,
        *,
        meeting_id: str,
        sources: list[Mapping[str, Any]],
        output: Mapping[str, Any],
        now_ms: int,
    ) -> dict[str, Any]:
        identity = self.mixed_recording_identity(meeting_id, sources)
        now_ms = max(0, int(now_ms))
        output_relative_path = _required(str(output.get("relative_path") or ""), "output.relative_path")
        if output_relative_path != identity["output_relative_path"]:
            raise ValueError("mixed output path does not match its stable asset identity")
        output_sha256 = _required(str(output.get("sha256") or ""), "output.sha256")
        if not re.fullmatch(r"[a-f0-9]{64}", output_sha256):
            raise ValueError("mixed output sha256 is invalid")
        sample_rate_hz = int(output.get("sample_rate_hz") or 0)
        duration_ms = int(output.get("duration_ms") or 0)
        file_size_bytes = int(output.get("file_size_bytes") or 0)
        timeline_start_ms = max(0, int(output.get("timeline_start_ms") or 0))
        if min(sample_rate_hz, duration_ms, file_size_bytes) <= 0:
            raise ValueError("mixed output dimensions must be positive")

        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            self._check_mixed_sources_locked(identity, meeting_id)
            existing = self._conn.execute(
                "SELECT * FROM recording_derivations WHERE asset_id = ?",
                (identity["asset_id"],),
            ).fetchone()
            if existing is None:
                derivation = self._insert_mixed_derivation_locked(
                    identity=identity, meeting_id=meeting_id, output_relative_path=output_relative_path,
                    output_sha256=output_sha256, sample_rate_hz=sample_rate_hz, duration_ms=duration_ms,
                    file_size_bytes=file_size_bytes, timeline_start_ms=timeline_start_ms, now_ms=now_ms,
                )
            else:
                if (
                    existing["status"] != "ready"
                    or existing["output_relative_path"] != output_relative_path
                    or existing["output_sha256"] != output_sha256
                ):
                    raise ValueError("mixed recording identity conflicts with stored output")
                derivation = self._recording_derivation_dict(existing)
        return derivation

    def list_recording_derivations(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_derivations WHERE meeting_id = ? ORDER BY created_at_ms, asset_id",
                (meeting_id,),
            ).fetchall()
        return [self._recording_derivation_dict(row) for row in rows]

    def get_recording_derivation(self, meeting_id: str, asset_id: str) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        asset_id = _required(asset_id, "asset_id")
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recording_derivations WHERE meeting_id = ? AND asset_id = ?",
                (meeting_id, asset_id),
            ).fetchone()
        if row is None:
            raise KeyError(f"recording derivation not found: {meeting_id}/{asset_id}")
        return self._recording_derivation_dict(row)

    def list_audio_chunks(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? ORDER BY track, epoch, chunk_seq",
                (meeting_id,),
            ).fetchall()
        return [self._audio_chunk_dict(row) for row in rows]

    def get_recording_session(
        self,
        meeting_id: str,
        *,
        track: str,
        epoch: int,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        epoch = int(epoch)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, track, epoch),
            ).fetchone()
        if row is None:
            raise KeyError(f"recording session not found: {meeting_id}/{track}/{epoch}")
        return self._recording_session_dict(row)

    def list_recording_sessions(self, meeting_id: str) -> list[dict[str, Any]]:
        meeting_id = _required(meeting_id, "meeting_id")
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recording_sessions WHERE meeting_id = ? ORDER BY track, epoch",
                (meeting_id,),
            ).fetchall()
        return [self._recording_session_dict(row) for row in rows]

    def list_recording_exports(
        self,
        *,
        meeting_id: str | None = None,
    ) -> list[dict[str, Any]]:
        with self._lock:
            if meeting_id is None:
                rows = self._conn.execute("SELECT * FROM recording_exports ORDER BY created_at_ms, id").fetchall()
            else:
                meeting_id = _required(meeting_id, "meeting_id")
                rows = self._conn.execute(
                    "SELECT * FROM recording_exports WHERE meeting_id = ? ORDER BY created_at_ms, id",
                    (meeting_id,),
                ).fetchall()
        return [self._recording_export_dict(row) for row in rows]

    def _check_mixed_sources_locked(self, identity: Mapping[str, Any], meeting_id: str) -> None:
        for source in identity["sources"]:
            current = self._conn.execute(
                "SELECT status, output_relative_path, output_sha256 FROM recording_sessions "
                "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (meeting_id, source["track_id"], source["epoch"]),
            ).fetchone()
            if (
                current is None
                or current["status"] != "ready"
                or current["output_relative_path"] != source["output_relative_path"]
                or current["output_sha256"] != source["output_sha256"]
            ):
                raise RuntimeError(f"source track changed before mixed asset registration: {source['track_id']}")

    def _insert_mixed_derivation_locked(
        self,
        identity: Mapping[str, Any],
        meeting_id: str,
        output_relative_path: str,
        output_sha256: str,
        sample_rate_hz: int,
        duration_ms: int,
        file_size_bytes: int,
        timeline_start_ms: int,
        now_ms: int,
    ) -> dict[str, Any]:
        self._conn.execute(
            "INSERT INTO recording_derivations ("
            "asset_id, meeting_id, kind, derivation, status, source_fingerprint, "
            "sources_json, output_relative_path, output_sha256, sample_rate_hz, duration_ms, "
            "file_size_bytes, timeline_start_ms, created_at_ms, updated_at_ms"
            ") VALUES (?, ?, 'mixed', 'local_pcm16_timeline_mix', 'ready', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                identity["asset_id"],
                meeting_id,
                identity["source_fingerprint"],
                _json_dump(identity["sources"]),
                output_relative_path,
                output_sha256,
                sample_rate_hz,
                duration_ms,
                file_size_bytes,
                timeline_start_ms,
                now_ms,
                now_ms,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM recording_derivations WHERE asset_id = ?",
            (identity["asset_id"],),
        ).fetchone()
        derivation = self._recording_derivation_dict(row)
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type="recording.mixed.ready",
            aggregate_type="recording_derivation",
            aggregate_id=identity["asset_id"],
            occurred_at_ms=now_ms,
            idempotency_key=f"recording.mixed.ready:{identity['source_fingerprint']}",
            payload=derivation,
            correlation_id=meeting_id,
        )
        return derivation
