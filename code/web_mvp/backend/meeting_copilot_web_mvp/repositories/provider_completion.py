from __future__ import annotations

import hashlib
from typing import Any

from .constants import REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE
from .projection_utils import _json_dump
from .validation import (
    _normalized_realtime_provider_attempt_generation,
    _normalized_realtime_provider_attempt_token,
    _required,
)


class ProviderCompletionMixin:
    def finish_realtime_provider_attempt(
        self,
        *,
        meeting_id: str,
        reservation_id: str,
        status: str,
        reason: str | None = None,
        attempt_token: str | None = None,
        attempt_generation: int | None = None,
        finished_at_ms: int,
    ) -> dict[str, Any]:
        """Commit or release a prior reservation exactly once.

        ``attempt_token`` is the compare-and-swap fence returned by
        :meth:`reserve_realtime_provider_attempt`. It is optional only for
        backwards compatibility with pre-fence callers; new callers must pass
        it so a late completion cannot finish a newer TTL-reused reservation.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        reservation_id = _required(reservation_id, "reservation_id")
        normalized_status = _required(status, "status").strip().lower()
        if normalized_status not in {"committed", "released", "superseded", "expired"}:
            raise ValueError("reservation finish status is invalid")
        normalized_reason = str(reason or "").strip()[:256]
        normalized_attempt_token = _normalized_realtime_provider_attempt_token(attempt_token)
        normalized_attempt_generation = _normalized_realtime_provider_attempt_generation(
            attempt_generation
        )
        if attempt_generation is not None and normalized_attempt_generation is None:
            raise ValueError("attempt_generation must be a positive integer")
        normalized_finished_at_ms = max(0, int(finished_at_ms))
        return self._finish_validated_provider_attempt(
            meeting_id, reservation_id, normalized_attempt_token, normalized_attempt_generation,
            normalized_status, normalized_reason, normalized_finished_at_ms,
        )

    def _unknown_provider_attempt_result(self, current, reservation_id, normalized_attempt_token):
        if current is None:
            result = {
                "reservation_id": reservation_id,
                "status": "unknown",
                "finished": False,
                "idempotent": True,
            }
            if normalized_attempt_token is not None:
                result.update(
                    {
                        "stale": True,
                        "ignored": True,
                        "reason": "reservation_attempt_unknown",
                    }
                )
            return result
        return None

    def _current_provider_attempt_fence(self, current):
        try:
            current_token = _normalized_realtime_provider_attempt_token(
                current.get("attempt_token")
            )
        except ValueError:
            current_token = None
        current_generation = _normalized_realtime_provider_attempt_generation(
            current.get("attempt_generation")
        )
        return current_token, current_generation

    def _existing_provider_completion_result(
        self, normalized_attempt_token, normalized_attempt_generation, current_token, current_generation,
        current,
    ):
        if (
            normalized_attempt_token is None
            and normalized_attempt_generation is None
            and current_token is not None
            and current_generation is not None
            and current_generation > 1
        ):
            # Once an id has been reused, a legacy tokenless completion is
            # inherently ambiguous. Reject it rather than allowing an old
            # worker to close the newer lifecycle. Generation one remains
            # compatible with callers written before the fence existed.
            return {
                **dict(current),
                "finished": False,
                "idempotent": True,
                "stale": True,
                "ignored": True,
                "reason": "reservation_attempt_token_required",
            }
        if normalized_attempt_token is not None and normalized_attempt_token != current_token:
            return {
                **dict(current),
                "finished": False,
                "idempotent": True,
                "stale": True,
                "ignored": True,
                "reason": "reservation_attempt_mismatch",
            }
        if (
            normalized_attempt_generation is not None
            and current_generation is not None
            and normalized_attempt_generation != current_generation
        ):
            return {
                **dict(current),
                "finished": False,
                "idempotent": True,
                "stale": True,
                "ignored": True,
                "reason": "reservation_attempt_mismatch",
            }
        if str(current.get("status") or "") != "reserved":
            return {
                **dict(current),
                "finished": True,
                "idempotent": True,
            }
        return None

    def _record_provider_completion_locked(
        self, reservation_id, current, normalized_status, normalized_reason, normalized_finished_at_ms,
        current_generation, current_token, meeting_id,
    ):
        payload = {
            "reservation_id": reservation_id,
            "job_id": str(current.get("job_id") or ""),
            "status": normalized_status,
            "reason": normalized_reason,
            "finished_at_ms": normalized_finished_at_ms,
        }
        if current_generation is not None:
            payload["attempt_generation"] = current_generation
        if current_token is not None:
            payload["attempt_token"] = current_token
        finish_digest = hashlib.sha256(_json_dump(payload).encode("utf-8")).hexdigest()[:24]
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type=REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
            aggregate_type="realtime_provider_reservation",
            aggregate_id=reservation_id,
            occurred_at_ms=normalized_finished_at_ms,
            idempotency_key=f"realtime_provider.reservation_finished:{reservation_id}:{finish_digest}",
            payload=payload,
            correlation_id=meeting_id,
            causation_id=reservation_id,
        )
        return payload

    def _finish_validated_provider_attempt(
        self, meeting_id, reservation_id, normalized_attempt_token, normalized_attempt_generation,
        normalized_status, normalized_reason, normalized_finished_at_ms,
    ):
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            states = self._realtime_provider_reservation_states_locked(meeting_id)
            current = states.get(reservation_id)
            early_result = self._unknown_provider_attempt_result(
                current, reservation_id, normalized_attempt_token,
            )
            if early_result is not None:
                return early_result
            current_token, current_generation = self._current_provider_attempt_fence(current)
            early_result = self._existing_provider_completion_result(
                normalized_attempt_token, normalized_attempt_generation, current_token,
                current_generation, current,
            )
            if early_result is not None:
                return early_result
            payload = self._record_provider_completion_locked(
                reservation_id, current, normalized_status, normalized_reason, normalized_finished_at_ms,
                current_generation, current_token, meeting_id,
            )
        return {
            **dict(current),
            **payload,
            "finished": True,
            "idempotent": False,
        }
