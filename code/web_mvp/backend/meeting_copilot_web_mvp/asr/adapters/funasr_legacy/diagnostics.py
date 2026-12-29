from __future__ import annotations

import math
from typing import Any, Mapping

from .wire import MAX_BOUNDARY_DIAGNOSTICS, _BoundaryAttempt


class _BoundaryDiagnostics:
    @property
    def boundary_diagnostics(self) -> list[dict[str, Any]]:
        """Return a bounded, content-free snapshot of boundary lifecycle data."""

        with self._state_lock:
            return self._boundary_diagnostics_snapshot_locked()

    def _boundary_diagnostics_snapshot_locked(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._boundary_diagnostics.values()]

    def _boundary_timestamp_ms(self, timestamp: float | None) -> float | None:
        if timestamp is None:
            return None
        return round(max(0.0, timestamp - self._started_at_monotonic) * 1_000, 2)

    def _get_boundary_diagnostic_locked(self, boundary_id: str) -> dict[str, Any]:
        diagnostic = self._boundary_diagnostics.get(boundary_id)
        if diagnostic is not None:
            return diagnostic
        # Keep this cache bounded even when a worker sends an unsolicited ACK.
        # Insert the new item after evicting the oldest entry so the current
        # boundary is never immediately removed from the returned snapshot.
        while len(self._boundary_diagnostics) >= MAX_BOUNDARY_DIAGNOSTICS:
            self._boundary_diagnostics.pop(next(iter(self._boundary_diagnostics)))
        diagnostic = {
            "boundary_id": boundary_id,
            "status": "pending",
            "enqueued_at_ms": None,
            "ack_received_at_ms": None,
            "ack_consumed_at_ms": None,
            "ack_latency_ms": None,
            "timeout_count": 0,
            "duplicate": None,
            "utterance_index": None,
            "drain_ms": None,
            "skipped_preview_bytes": 0,
            "skipped_silence_bytes": 0,
            "inference_calls": None,
            "inference_max_ms": None,
        }
        self._boundary_diagnostics[boundary_id] = diagnostic
        return diagnostic

    def _refresh_boundary_latency_locked(
        self,
        diagnostic: dict[str, Any],
        attempt: _BoundaryAttempt | None,
    ) -> None:
        if attempt is not None:
            diagnostic["enqueued_at_ms"] = self._boundary_timestamp_ms(
                attempt.enqueued_at_monotonic
            )
            if attempt.acknowledged_at_monotonic is not None:
                diagnostic["ack_received_at_ms"] = self._boundary_timestamp_ms(
                    attempt.acknowledged_at_monotonic
                )
                if attempt.enqueued_at_monotonic is not None:
                    diagnostic["ack_latency_ms"] = round(
                        max(
                            0.0,
                            attempt.acknowledged_at_monotonic
                            - attempt.enqueued_at_monotonic,
                        )
                        * 1_000,
                        2,
                    )

    def _record_boundary_ack_locked(
        self,
        boundary_id: str,
        event: Mapping[str, Any],
        attempt: _BoundaryAttempt | None,
        received_at: float,
    ) -> None:
        diagnostic = self._boundary_diagnostics.get(boundary_id)
        # An ACK for a boundary this session never issued is stale or
        # malformed. Keep it in the bounded ACK compatibility cache, but do
        # not let worker-controlled tokens create misleading diagnostics.
        if diagnostic is None and attempt is None:
            return
        if diagnostic is None:
            diagnostic = self._get_boundary_diagnostic_locked(boundary_id)
        diagnostic["status"] = "acknowledged"
        if attempt is not None and attempt.acknowledged_at_monotonic is None:
            attempt.acknowledged_at_monotonic = received_at
        if attempt is not None:
            self._refresh_boundary_latency_locked(diagnostic, attempt)
        elif diagnostic["ack_received_at_ms"] is None:
            diagnostic["ack_received_at_ms"] = self._boundary_timestamp_ms(received_at)
        duplicate = event.get("duplicate")
        if isinstance(duplicate, bool):
            diagnostic["duplicate"] = duplicate
        utterance_index = event.get("utterance_index")
        if (
            isinstance(utterance_index, int)
            and not isinstance(utterance_index, bool)
            and utterance_index >= 0
        ):
            diagnostic["utterance_index"] = utterance_index
        drain_ms = event.get("drain_ms")
        if (
            isinstance(drain_ms, (int, float))
            and not isinstance(drain_ms, bool)
            and math.isfinite(float(drain_ms))
            and drain_ms >= 0
        ):
            diagnostic["drain_ms"] = round(float(drain_ms), 2)
        skipped_silence_bytes = event.get("skipped_silence_bytes")
        if (
            isinstance(skipped_silence_bytes, int)
            and not isinstance(skipped_silence_bytes, bool)
            and skipped_silence_bytes >= 0
        ):
            diagnostic["skipped_silence_bytes"] = skipped_silence_bytes
        skipped_preview_bytes = event.get("skipped_preview_bytes")
        if (
            isinstance(skipped_preview_bytes, int)
            and not isinstance(skipped_preview_bytes, bool)
            and skipped_preview_bytes >= 0
        ):
            diagnostic["skipped_preview_bytes"] = skipped_preview_bytes
        inference_calls = event.get("inference_calls")
        if isinstance(inference_calls, int) and not isinstance(inference_calls, bool) and inference_calls >= 0:
            diagnostic["inference_calls"] = inference_calls
        inference_max_ms = event.get("inference_max_ms")
        if isinstance(inference_max_ms, (int, float)) and not isinstance(inference_max_ms, bool) and math.isfinite(inference_max_ms) and inference_max_ms >= 0:
            diagnostic["inference_max_ms"] = inference_max_ms

    def _snapshot_boundary_diagnostics(self) -> list[dict[str, Any]]:
        with self._state_lock:
            return self._boundary_diagnostics_snapshot_locked()
