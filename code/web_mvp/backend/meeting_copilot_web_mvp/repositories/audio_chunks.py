from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .errors import RecordingRecoveryConflict
from .validation import _required


@dataclass(frozen=True, slots=True)
class _AudioChunk:
    meeting_id: str
    track: str
    epoch: int
    chunk_seq: int
    relative_path: str
    sha256: str
    sample_rate_hz: int
    sample_count: int
    duration_ms: int
    file_size_bytes: int
    source_range: Mapping[str, int | None]


@dataclass(frozen=True, slots=True)
class _CaptureFence:
    normalized_lease_owner: str | None
    normalized_lease_ms: int
    recovery_generation: int | None
    recovery_expired_at_ms: int | None
    recovery_lease_owner: str | None


class AudioChunksMixin:
    def record_audio_chunk(
        self,
        *,
        meeting_id: str,
        track: str,
        epoch: int,
        chunk_seq: int,
        relative_path: str,
        sha256: str,
        sample_rate_hz: int,
        sample_count: int,
        duration_ms: int,
        file_size_bytes: int,
        now_ms: int,
        captured_at_ms: int | None = None,
        source_sequence_start: int | None = None,
        source_sequence_end: int | None = None,
        source_timestamp_start_ms: int | None = None,
        source_timestamp_end_ms: int | None = None,
        lease_owner: str | None = None,
        lease_ms: int | None = None,
        expected_capture_generation: int | None = None,
        require_lease_expired_at_ms: int | None = None,
        expected_capture_lease_owner: str | None = None,
    ) -> dict[str, Any]:
        meeting_id = _required(meeting_id, "meeting_id")
        track = _required(track, "track")
        relative_path = _required(relative_path, "relative_path")
        sha256 = _required(sha256, "sha256")
        epoch = int(epoch)
        chunk_seq = int(chunk_seq)
        sample_rate_hz = int(sample_rate_hz)
        sample_count = int(sample_count)
        duration_ms = int(duration_ms)
        file_size_bytes = int(file_size_bytes)
        now_ms = max(0, int(now_ms))
        normalized_captured_at_ms = max(0, int(captured_at_ms)) if captured_at_ms is not None else None
        source_range = self._normalize_audio_chunk_source_range(
            source_sequence_start=source_sequence_start,
            source_sequence_end=source_sequence_end,
            source_timestamp_start_ms=source_timestamp_start_ms,
            source_timestamp_end_ms=source_timestamp_end_ms,
        )
        normalized_lease_owner = str(lease_owner or "").strip() or None
        normalized_lease_ms = int(lease_ms or 0)
        recovery_generation = int(expected_capture_generation) if expected_capture_generation is not None else None
        recovery_expired_at_ms = (
            max(0, int(require_lease_expired_at_ms)) if require_lease_expired_at_ms is not None else None
        )
        recovery_lease_owner = str(expected_capture_lease_owner or "").strip() or None
        data = _AudioChunk(
            meeting_id, track, epoch, chunk_seq, relative_path, sha256,
            sample_rate_hz, sample_count, duration_ms, file_size_bytes, source_range,
        )
        fence = _CaptureFence(
            normalized_lease_owner, normalized_lease_ms, recovery_generation, recovery_expired_at_ms, recovery_lease_owner,
        )
        return self._commit_audio_chunk(data, fence, normalized_captured_at_ms, now_ms)

    def _commit_audio_chunk(
        self, data: _AudioChunk, fence: _CaptureFence, normalized_captured_at_ms: int | None, now_ms: int
    ) -> dict[str, Any]:
        self._validate_audio_chunk(data, fence)
        with self._write_transaction():
            self._prepare_chunk_meeting_locked(data, fence, now_ms)
            if normalized_captured_at_ms is None:
                normalized_captured_at_ms = self._resolve_chunk_clock_locked(data, now_ms)
            self._check_chunk_capture_locked(data, fence, now_ms)
            existing = self._conn.execute(
                "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? AND chunk_seq = ?",
                (data.meeting_id, data.track, data.epoch, data.chunk_seq),
            ).fetchone()
            values = {
                "relative_path": data.relative_path,
                "sha256": data.sha256,
                "sample_rate_hz": data.sample_rate_hz,
                "sample_count": data.sample_count,
                "duration_ms": data.duration_ms,
                "file_size_bytes": data.file_size_bytes,
                "captured_at_ms": normalized_captured_at_ms,
                **data.source_range,
            }
            if existing is not None:
                conflicts = {
                    field: (existing[field], value) for field, value in values.items() if existing[field] != value
                }
                if conflicts:
                    raise ValueError(f"audio chunk was retried with conflicting content: {conflicts}")
                return self._audio_chunk_dict(existing)
            self._insert_chunk_locked(data, normalized_captured_at_ms, now_ms)
            chunk = self._publish_chunk_locked(data, fence, now_ms)
        return chunk

    @staticmethod
    def _validate_audio_chunk(data: _AudioChunk, fence: _CaptureFence) -> None:
        if data.epoch < 0 or data.chunk_seq < 0:
            raise ValueError("audio epoch and chunk_seq must be non-negative")
        if min(data.sample_rate_hz, data.sample_count, data.duration_ms, data.file_size_bytes) <= 0:
            raise ValueError("audio chunk dimensions must be positive")
        if (fence.normalized_lease_owner is None) != (fence.normalized_lease_ms <= 0):
            raise ValueError("lease_owner and positive lease_ms must be provided together")
        if fence.recovery_generation is None and (fence.recovery_expired_at_ms is not None or fence.recovery_lease_owner is not None):
            raise ValueError("recording recovery fence requires expected_capture_generation")
        if fence.recovery_generation is not None and ((fence.recovery_expired_at_ms is None) == (fence.recovery_lease_owner is None)):
            raise ValueError("recording recovery requires exactly one lease-expiry or lease-owner fence")
        if fence.recovery_generation is not None and fence.recovery_generation <= 0:
            raise ValueError("expected_capture_generation must be positive")

    def _prepare_chunk_meeting_locked(self, data: _AudioChunk, fence: _CaptureFence, now_ms: int) -> None:
        self._raise_if_tombstoned_locked(data.meeting_id)
        if fence.recovery_generation is not None:
            recovery_lease = self._conn.execute(
                "SELECT status, capture_generation, lease_owner, lease_until_ms "
                "FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (data.meeting_id, data.track, data.epoch),
            ).fetchone()
            if (
                recovery_lease is None
                or recovery_lease["status"] != "active"
                or int(recovery_lease["capture_generation"]) != fence.recovery_generation
                or (
                    fence.recovery_expired_at_ms is not None
                    and int(recovery_lease["lease_until_ms"] or 0) > fence.recovery_expired_at_ms
                )
                or (fence.recovery_lease_owner is not None and recovery_lease["lease_owner"] != fence.recovery_lease_owner)
            ):
                raise RecordingRecoveryConflict("recording capture changed after the recovery scan")
        self._conn.execute(
            "INSERT INTO meetings ("
            "id, state, started_at_ms, latest_seq, revision, created_at_ms, updated_at_ms"
            ") VALUES (?, 'live', ?, 0, 1, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "state = CASE WHEN meetings.state = 'ended' THEN 'ended' ELSE 'live' END, "
            "updated_at_ms = excluded.updated_at_ms",
            (data.meeting_id, now_ms, now_ms, now_ms),
        )

    def _resolve_chunk_clock_locked(self, data: _AudioChunk, now_ms: int) -> int:
        recording_clock = self._conn.execute(
            "SELECT started_at_ms FROM recording_sessions WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (data.meeting_id, data.track, data.epoch),
        ).fetchone()
        if recording_clock is not None:
            timeline_start_ms = int(recording_clock["started_at_ms"])
        else:
            meeting_clock = self._conn.execute(
                "SELECT started_at_ms FROM meetings WHERE id = ?",
                (data.meeting_id,),
            ).fetchone()
            timeline_start_ms = int(meeting_clock["started_at_ms"] or now_ms)
        prior_duration_ms = int(
            self._conn.execute(
                "SELECT COALESCE(SUM(duration_ms), 0) FROM audio_chunks "
                "WHERE meeting_id = ? AND track = ? AND epoch = ? AND chunk_seq < ?",
                (data.meeting_id, data.track, data.epoch, data.chunk_seq),
            ).fetchone()[0]
        )
        return timeline_start_ms + prior_duration_ms

    def _check_chunk_capture_locked(self, data: _AudioChunk, fence: _CaptureFence, now_ms: int) -> None:
        if fence.normalized_lease_owner is not None:
            lease = self._conn.execute(
                "SELECT status, lease_owner, lease_until_ms FROM recording_sessions "
                "WHERE meeting_id = ? AND track = ? AND epoch = ?",
                (data.meeting_id, data.track, data.epoch),
            ).fetchone()
            if lease is None:
                raise KeyError(f"recording session not found: {data.meeting_id}/{data.track}/{data.epoch}")
            if (
                lease["status"] != "active"
                or lease["lease_owner"] != fence.normalized_lease_owner
                or int(lease["lease_until_ms"] or 0) <= now_ms
            ):
                raise RuntimeError("recording lease was lost before committing audio")

    def _insert_chunk_locked(self, data: _AudioChunk, normalized_captured_at_ms: int, now_ms: int) -> None:
        self._conn.execute(
            "INSERT INTO audio_chunks ("
            "meeting_id, track, epoch, chunk_seq, relative_path, sha256, sample_rate_hz, "
            "sample_count, duration_ms, file_size_bytes, status, captured_at_ms, created_at_ms, "
            "source_sequence_start, source_sequence_end, source_timestamp_start_ms, "
            "source_timestamp_end_ms"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'committed', ?, ?, ?, ?, ?, ?)",
            (
                data.meeting_id,
                data.track,
                data.epoch,
                data.chunk_seq,
                data.relative_path,
                data.sha256,
                data.sample_rate_hz,
                data.sample_count,
                data.duration_ms,
                data.file_size_bytes,
                normalized_captured_at_ms,
                now_ms,
                data.source_range["source_sequence_start"],
                data.source_range["source_sequence_end"],
                data.source_range["source_timestamp_start_ms"],
                data.source_range["source_timestamp_end_ms"],
            ),
        )

    def _publish_chunk_locked(self, data: _AudioChunk, fence: _CaptureFence, now_ms: int) -> dict[str, Any]:
        aggregate = self._recording_aggregate_locked(data.meeting_id, data.track, data.epoch)
        self._conn.execute(
            "UPDATE recording_sessions SET chunk_count = ?, sample_count = ?, "
            "duration_ms = ?, file_size_bytes = ?, journal_sha256 = ?, "
            "lease_until_ms = CASE WHEN ? IS NULL THEN lease_until_ms ELSE ? END, "
            "updated_at_ms = ? WHERE meeting_id = ? AND track = ? AND epoch = ?",
            (
                aggregate["chunk_count"],
                aggregate["sample_count"],
                aggregate["duration_ms"],
                aggregate["file_size_bytes"],
                aggregate["journal_sha256"],
                fence.normalized_lease_owner,
                now_ms + fence.normalized_lease_ms,
                now_ms,
                data.meeting_id,
                data.track,
                data.epoch,
            ),
        )
        row = self._conn.execute(
            "SELECT * FROM audio_chunks WHERE meeting_id = ? AND track = ? AND epoch = ? AND chunk_seq = ?",
            (data.meeting_id, data.track, data.epoch, data.chunk_seq),
        ).fetchone()
        chunk = self._audio_chunk_dict(row)
        self._append_event_locked(
            meeting_id=data.meeting_id,
            event_type="recording.chunk.committed",
            aggregate_type="audio_chunk",
            aggregate_id=f"{data.track}:{data.epoch}:{data.chunk_seq}",
            occurred_at_ms=now_ms,
            idempotency_key=f"recording.chunk:{data.track}:{data.epoch}:{data.chunk_seq}",
            payload=chunk,
            correlation_id=data.meeting_id,
        )
        return chunk
