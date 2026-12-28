from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Callable, Mapping

from .constants import (
    _REALTIME_PROVIDER_CIRCUIT_COLUMNS,
    _REALTIME_PROVIDER_IDENTITY_PATTERN,
    REALTIME_PROVIDER_RESERVATION_EVENT_TYPE,
    REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
)
from .validation import (
    _normalized_realtime_provider_attempt_generation,
    _normalized_realtime_provider_attempt_token,
    _required,
)


class ProviderCircuitMixin:
    def transact_realtime_provider_circuit(
        self,
        identity_key: str,
        mutation: Callable[
            [dict[str, Any] | None],
            tuple[Mapping[str, Any], Any],
        ],
    ) -> Any:
        """Atomically read, mutate, and persist one Provider circuit row.

        The synchronous callback runs while ``BEGIN IMMEDIATE`` owns SQLite's
        write reservation. Half-open admission and permit completion therefore
        share one compare-and-swap boundary across repository instances.
        """

        normalized_identity = str(identity_key or "").strip().lower()
        if _REALTIME_PROVIDER_IDENTITY_PATTERN.fullmatch(normalized_identity) is None:
            raise ValueError("realtime Provider identity must be a full SHA-256 digest")
        if not callable(mutation):
            raise TypeError("realtime Provider circuit mutation must be callable")

        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM realtime_provider_circuits WHERE identity_key = ?",
                (normalized_identity,),
            ).fetchone()
            next_state, result = mutation(dict(row) if row is not None else None)
            if not isinstance(next_state, Mapping):
                raise TypeError("realtime Provider circuit mutation must return a state mapping")
            values = dict(next_state)
            try:
                parameters = [
                    normalized_identity,
                    *(values[column] for column in _REALTIME_PROVIDER_CIRCUIT_COLUMNS),
                ]
            except KeyError as exc:
                raise ValueError(
                    f"realtime Provider circuit state is missing {exc.args[0]}"
                ) from exc
            self._conn.execute(
                "INSERT INTO realtime_provider_circuits ("
                "identity_key, state, failure_count, last_failure_class, opened_at_ms, "
                "open_until_ms, backoff_source, half_open_permit_token, "
                "half_open_lease_until_ms, epoch, revision, updated_at_ms"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(identity_key) DO UPDATE SET "
                "state = excluded.state, failure_count = excluded.failure_count, "
                "last_failure_class = excluded.last_failure_class, "
                "opened_at_ms = excluded.opened_at_ms, "
                "open_until_ms = excluded.open_until_ms, "
                "backoff_source = excluded.backoff_source, "
                "half_open_permit_token = excluded.half_open_permit_token, "
                "half_open_lease_until_ms = excluded.half_open_lease_until_ms, "
                "epoch = excluded.epoch, revision = excluded.revision, "
                "updated_at_ms = excluded.updated_at_ms",
                parameters,
            )
        return result

    @staticmethod
    def _realtime_provider_attempt_token(
        *,
        meeting_id: str,
        reservation_id: str,
        job_id: str,
        attempt_generation: int,
        reserved_at_ms: int,
        expires_at_ms: int,
    ) -> str:
        """Derive a stable opaque fence for one reservation lifecycle.

        The generation is included in the digest so reusing an id after its
        TTL always yields a different token, even when every other request
        field is identical.  A deterministic token also lets a worker recover
        the same active reservation after a response-loss/retry window.
        """

        return hashlib.sha256(
            "\x1f".join(
                (
                    meeting_id,
                    reservation_id,
                    job_id,
                    str(attempt_generation),
                    str(reserved_at_ms),
                    str(expires_at_ms),
                )
            ).encode("utf-8")
        ).hexdigest()

    def _next_realtime_provider_attempt_generation_locked(
        self,
        meeting_id: str,
        reservation_id: str,
    ) -> int:
        """Return the next lifecycle generation for one reusable id.

        Older databases did not persist a generation. Counting their reserve
        events keeps the first migrated attempt fenced as generation one and
        still makes every subsequent reuse strictly newer.
        """

        rows = self._conn.execute(
            "SELECT payload_json FROM meeting_events "
            "WHERE meeting_id = ? AND type = ? ORDER BY seq",
            (meeting_id, REALTIME_PROVIDER_RESERVATION_EVENT_TYPE),
        ).fetchall()
        generation = 0
        reserve_count = 0
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            if str(payload.get("reservation_id") or "").strip() != reservation_id:
                continue
            reserve_count += 1
            parsed = _normalized_realtime_provider_attempt_generation(
                payload.get("attempt_generation")
            )
            if parsed is not None:
                generation = max(generation, parsed)
        return max(generation, reserve_count) + 1

    def _realtime_provider_reservation_states_locked(
        self,
        meeting_id: str,
    ) -> dict[str, dict[str, Any]]:
        """Replay reservation events into the latest state for each reservation."""

        rows = self._conn.execute(
            "SELECT seq, type, payload_json FROM meeting_events "
            "WHERE meeting_id = ? AND type IN (?, ?) ORDER BY seq",
            (
                meeting_id,
                REALTIME_PROVIDER_RESERVATION_EVENT_TYPE,
                REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
            ),
        ).fetchall()
        states: dict[str, dict[str, Any]] = {}
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping):
                continue
            reservation_id = str(payload.get("reservation_id") or "").strip()
            if not reservation_id:
                continue
            if row["type"] == REALTIME_PROVIDER_RESERVATION_EVENT_TYPE:
                if str(payload.get("status") or "reserved") != "reserved":
                    continue
                states[reservation_id] = {
                    **dict(payload),
                    "status": "reserved",
                    "event_seq": int(row["seq"]),
                }
                continue
            current = states.get(reservation_id)
            try:
                current_token = (
                    _normalized_realtime_provider_attempt_token(current.get("attempt_token"))
                    if isinstance(current, Mapping)
                    else None
                )
                finish_token = _normalized_realtime_provider_attempt_token(
                    payload.get("attempt_token")
                )
            except ValueError:
                # A malformed historical payload must not make the entire
                # meeting snapshot unreadable. Treat that finish as stale.
                continue
            # A reservation id may be reused after its TTL. A finish from the
            # old provider call must never close the newer lifecycle. Legacy
            # finish events without a token are accepted only while the latest
            # lifecycle is also legacy; tokenized lifecycles are fenced.
            if current_token is not None and finish_token != current_token:
                continue
            if current_token is None and finish_token is not None:
                continue
            self._apply_provider_finish_to_snapshot(current, reservation_id, payload, row, states)
        return states

    def _apply_provider_finish_to_snapshot(self, current, reservation_id, payload, row, states):
        current = dict(current or {})
        current.update(
            {
                "reservation_id": reservation_id,
                "status": str(payload.get("status") or "finished"),
                "finish_reason": str(payload.get("reason") or ""),
                "finished_at_ms": payload.get("finished_at_ms"),
                "event_seq": int(row["seq"]),
            }
        )
        # Preserve the identifying fields even when a finish event is the
        # only event visible after an interrupted migration.
        for key in (
            "job_id",
            "episode_ids",
            "episode_descriptors",
            "candidate_keys",
            "priority",
            "reserved_at_ms",
            "expires_at_ms",
            "attempt_generation",
            "attempt_token",
            "superseded_by",
        ):
            if key in payload:
                current[key] = payload[key]
        states[reservation_id] = current

    def _active_realtime_provider_reservations_locked(
        self,
        meeting_id: str,
        *,
        now_ms: int,
    ) -> dict[str, dict[str, Any]]:
        active: dict[str, dict[str, Any]] = {}
        for reservation_id, payload in self._realtime_provider_reservation_states_locked(meeting_id).items():
            if str(payload.get("status") or "") != "reserved":
                continue
            try:
                expires_at_ms = int(payload.get("expires_at_ms"))
            except (TypeError, ValueError, OverflowError):
                continue
            if expires_at_ms > now_ms:
                active[reservation_id] = payload
        return active

    @staticmethod
    def _public_realtime_provider_reservation(
        payload: Mapping[str, Any],
        *,
        now_ms: int,
    ) -> dict[str, Any]:
        """Expose a bounded reservation view with a derived terminal state."""

        result = {
            key: payload.get(key)
            for key in (
                "reservation_id",
                "job_id",
                "episode_ids",
                "candidate_keys",
                "priority",
                "attempt_generation",
                "attempt_token",
                "reserved_at_ms",
                "expires_at_ms",
                "finished_at_ms",
                "finish_reason",
                "superseded_by",
                "event_seq",
            )
            if key in payload
        }
        status = str(payload.get("status") or "unknown")
        result["status"] = status
        result["active"] = status == "reserved"
        result["expired"] = False
        if status == "reserved":
            try:
                expires_at_ms = int(payload.get("expires_at_ms"))
            except (TypeError, ValueError, OverflowError):
                expires_at_ms = None
            if expires_at_ms is not None and expires_at_ms <= now_ms:
                result.update(
                    {
                        "status": "expired",
                        "active": False,
                        "expired": True,
                        "finish_reason": str(payload.get("finish_reason") or "ttl_expired"),
                    }
                )
        return result

    def realtime_provider_reservation_snapshot(
        self,
        meeting_id: str,
        *,
        now_ms: int | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Return latest reservation state for the public read model.

        The returned status is replay-derived, rather than copied from an
        earlier ``coach_decision.provider_reservation`` envelope. In
        particular, a finish event appended after ``meeting.intelligence.applied``
        is visible immediately, and an un-finished reservation past its TTL is
        reported as ``expired``.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        normalized_now_ms = (
            max(0, int(now_ms))
            if now_ms is not None
            else time.time_ns() // 1_000_000
        )
        with self._lock:
            states = self._realtime_provider_reservation_states_locked(meeting_id)
            return {
                reservation_id: self._public_realtime_provider_reservation(
                    payload,
                    now_ms=normalized_now_ms,
                )
                for reservation_id, payload in states.items()
            }

    @staticmethod
    def _realtime_provider_reservation_ids(
        values: Any,
        *,
        field: str,
    ) -> list[str]:
        if values is None:
            return []
        if isinstance(values, (str, bytes)):
            values = [values]
        try:
            iterator = iter(values)
        except TypeError as exc:
            raise ValueError(f"{field} must be a sequence of strings") from exc
        normalized: list[str] = []
        for value in iterator:
            item = str(value or "").strip()
            if not item:
                continue
            if len(item) > 256:
                raise ValueError(f"{field} values must be at most 256 characters")
            if item not in normalized:
                normalized.append(item)
        return sorted(normalized)
