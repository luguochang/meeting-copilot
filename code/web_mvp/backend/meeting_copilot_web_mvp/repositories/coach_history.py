from __future__ import annotations

import json
import time
from typing import Any, Mapping

from .intelligence_context import (
    _LOCAL_REFLEX_EVENT_TYPES,
    _coach_decision_has_pi_provider_attempt,
    _eligible_coach_candidate_events,
    _normalized_coach_episode_descriptor,
    _timing_ms,
)
from .validation import _required


class CoachHistoryMixin:

    def recent_coach_candidate_keys(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
    ) -> set[str]:
        """Return durable candidate identities used by the realtime cooldown."""

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' AND occurred_at_ms >= ? "
                "ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
        keys: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload_json"] or "{}")
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping) or not _coach_decision_has_pi_provider_attempt(
                decision
            ):
                continue
            # Only candidates actually sent on that Pi attempt consume
            # cooldown. Detected and suppressed events remain audit-only.
            for candidate in _eligible_coach_candidate_events(decision):
                candidate_key = candidate.get("candidate_key")
                if isinstance(candidate_key, str) and candidate_key.strip():
                    keys.add(candidate_key.strip())
            candidate_key = decision.get("candidate_key")
            if isinstance(candidate_key, str) and candidate_key.strip():
                keys.add(candidate_key.strip())
        return keys

    def recent_local_reflex_kinds(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
    ) -> set[str]:
        """Return only locally projected intervention kinds for their own cooldown."""

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' AND occurred_at_ms >= ? "
                "ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
        kinds: set[str] = set()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(payload, Mapping) or payload.get("source") != "local_reflex":
                continue
            decision = payload.get("coach_decision")
            intervention = payload.get("coach_intervention")
            if (
                not isinstance(decision, Mapping)
                or not isinstance(intervention, Mapping)
                or decision.get("status") != "intervention"
                or decision.get("origin") != "local_reflex"
                or decision.get("pi_provider_attempted") is not False
            ):
                continue
            local_reflex_kind = str(
                intervention.get("local_reflex_kind")
                or decision.get("local_reflex_kind")
                or ""
            ).strip()
            event_type = str(intervention.get("event_type") or "").strip()
            if _LOCAL_REFLEX_EVENT_TYPES.get(local_reflex_kind) == event_type:
                kinds.add(local_reflex_kind)
        return kinds

    def active_local_reflex_kind(
        self,
        meeting_id: str,
        *,
        now_ms: int,
        limit: int = 64,
    ) -> str | None:
        """Return the latest coach decision's active local-reflex kind, if any.

        Historical local cards are append-only, so a time-bounded scan alone
        cannot tell whether a newer decision superseded one. Cooldown may
        suppress work only when the latest explicit coach decision is itself
        a still-valid, retained local intervention.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        now_ms = max(0, int(now_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' ORDER BY seq DESC LIMIT ?",
                (meeting_id, limit),
            ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                return None
            if not isinstance(payload, Mapping):
                return None
            decision = payload.get("coach_decision")
            if not isinstance(decision, Mapping):
                continue
            return self._classify_retained_local_reflex(payload, decision, now_ms)
        return None

    def _classify_retained_local_reflex(self, payload, decision, now_ms):
        intervention = payload.get("coach_intervention")
        if not isinstance(intervention, Mapping):
            return None
        local_reflex_kind = str(
            decision.get("local_reflex_kind") or ""
        ).strip()
        intervention_kind = str(
            intervention.get("local_reflex_kind") or ""
        ).strip()
        event_type = str(intervention.get("event_type") or "").strip()
        valid_until_ms = _timing_ms(decision.get("valid_until_ms"))
        intervention_valid_until_ms = _timing_ms(
            intervention.get("valid_until_ms")
        )
        if (
            payload.get("source") != "local_reflex"
            or payload.get("llm_called") is not False
            or payload.get("llm_call_status") != "not_called"
            or payload.get("origin") != "local_reflex"
            or payload.get("runtime_used") != "local_reflex"
            or payload.get("pi_provider_attempted") is not False
            or decision.get("origin") != "local_reflex"
            or decision.get("runtime_used") != "local_reflex"
            or decision.get("pi_provider_attempted") is not False
            or decision.get("status") != "intervention"
            or decision.get("lifecycle_action") != "retain"
            or decision.get("superseded_by") is not None
            or intervention.get("origin") != "local_reflex"
            or intervention.get("runtime_used") != "local_reflex"
            or intervention.get("pi_provider_attempted") is not False
            or intervention.get("status") != "intervention"
            or intervention.get("lifecycle_action") != "retain"
            or intervention.get("superseded_by") is not None
            or not local_reflex_kind
            or intervention_kind != local_reflex_kind
            or _LOCAL_REFLEX_EVENT_TYPES.get(local_reflex_kind) != event_type
            or valid_until_ms is None
            or intervention_valid_until_ms != valid_until_ms
            or valid_until_ms <= now_ms
        ):
            return None
        return local_reflex_kind

    def recent_coach_episode_priorities(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
        now_ms: int | None = None,
    ) -> dict[str, int]:
        """Return the highest attempted priority for each durable Pi episode.

        In-flight reservations are included alongside applied decisions. This
        matters after a worker restart: a Provider call may have started before
        its ``meeting.intelligence.applied`` event was committed.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        normalized_now_ms = (
            max(0, int(now_ms))
            if now_ms is not None
            else time.time_ns() // 1_000_000
        )
        with self._lock:
            rows = self._conn.execute(
                "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
                "AND type = 'meeting.intelligence.applied' AND occurred_at_ms >= ? "
                "ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
            active_reservations = self._active_realtime_provider_reservations_locked(
                meeting_id,
                now_ms=normalized_now_ms,
            )

        priorities = self._observed_coach_episode_priorities(rows)
        for reservation in active_reservations.values():
            raw_priority = reservation.get("priority")
            if isinstance(raw_priority, bool):
                continue
            try:
                priority = int(raw_priority)
            except (TypeError, ValueError, OverflowError):
                continue
            if priority < 0:
                continue
            for raw_episode_id in reservation.get("episode_ids") or []:
                episode_id = str(raw_episode_id or "").strip()
                if episode_id:
                    priorities[episode_id] = max(priority, priorities.get(episode_id, priority))
        return priorities

    def _observed_coach_episode_priorities(self, rows):
        priorities: dict[str, int] = {}
        for row in rows:
            payload = json.loads(row["payload_json"] or "{}")
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping) or not _coach_decision_has_pi_provider_attempt(
                decision
            ):
                continue
            for candidate in _eligible_coach_candidate_events(decision):
                episode_id = candidate.get("episode_id")
                raw_priority = candidate.get("candidate_priority")
                if not isinstance(episode_id, str) or not episode_id.strip():
                    continue
                if isinstance(raw_priority, bool):
                    continue
                try:
                    priority = int(raw_priority)
                except (TypeError, ValueError, OverflowError):
                    continue
                if priority < 0:
                    continue
                normalized_episode_id = episode_id.strip()
                priorities[normalized_episode_id] = max(
                    priority,
                    priorities.get(normalized_episode_id, priority),
                )
        return priorities

    def recent_coach_episode_descriptors(
        self,
        meeting_id: str,
        *,
        since_ms: int,
        limit: int = 64,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return attempted episode lineage for bounded cross-window matching.

        This contains no transcript text. Applied Pi decisions are bounded by
        ``since_ms``; in-flight reservations additionally remain visible only
        until their durable TTL, mirroring the cooldown source exactly.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        since_ms = max(0, int(since_ms))
        limit = int(limit)
        if not 1 <= limit <= 256:
            raise ValueError("limit must be between 1 and 256")
        normalized_now_ms = (
            max(0, int(now_ms))
            if now_ms is not None
            else time.time_ns() // 1_000_000
        )
        with self._lock:
            rows = self._conn.execute(
                "SELECT occurred_at_ms, payload_json FROM meeting_events "
                "WHERE meeting_id = ? AND type = 'meeting.intelligence.applied' "
                "AND occurred_at_ms >= ? ORDER BY seq DESC LIMIT ?",
                (meeting_id, since_ms, limit),
            ).fetchall()
            active_reservations = self._active_realtime_provider_reservations_locked(
                meeting_id,
                now_ms=normalized_now_ms,
            )

        return self._project_attempted_episode_descriptors(rows, active_reservations)

    def _project_attempted_episode_descriptors(self, rows, active_reservations):
        descriptors: dict[str, dict[str, Any]] = {}

        def retain(raw: Any, *, attempted_at_ms: Any) -> None:
            descriptor = _normalized_coach_episode_descriptor(raw)
            normalized_attempted_at_ms = _timing_ms(attempted_at_ms)
            if descriptor is None or normalized_attempted_at_ms is None:
                return
            episode_id = str(descriptor["episode_id"])
            previous = descriptors.get(episode_id)
            previous_attempted_at_ms = (
                int(previous["attempted_at_ms"])
                if previous is not None
                else -1
            )
            if normalized_attempted_at_ms < previous_attempted_at_ms:
                return
            descriptors[episode_id] = {
                **descriptor,
                "attempted_at_ms": normalized_attempted_at_ms,
            }

        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            decision = payload.get("coach_decision") if isinstance(payload, Mapping) else None
            if not isinstance(decision, Mapping) or not _coach_decision_has_pi_provider_attempt(
                decision
            ):
                continue
            for candidate in _eligible_coach_candidate_events(decision):
                retain(candidate, attempted_at_ms=row["occurred_at_ms"])
        for reservation in active_reservations.values():
            for descriptor in reservation.get("episode_descriptors") or []:
                retain(descriptor, attempted_at_ms=reservation.get("reserved_at_ms"))
        return sorted(
            descriptors.values(),
            key=lambda item: (int(item["attempted_at_ms"]), item["episode_id"]),
            reverse=True,
        )
