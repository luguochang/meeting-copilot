from __future__ import annotations

import hashlib
from typing import Any, Mapping

from .constants import (
    MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS,
    REALTIME_PROVIDER_RESERVATION_EVENT_TYPE,
    REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
)
from .intelligence_context import (
    _coach_episode_descriptors_are_contiguous,
    _normalized_coach_episode_descriptor,
)
from .projection_utils import _json_dump
from .validation import _required


class ProviderAdmissionMixin:
    def reserve_realtime_provider_attempt(
        self,
        *,
        meeting_id: str,
        job_id: str,
        reservation_id: str,
        episode_ids: Any,
        episode_descriptors: Any = None,
        candidate_keys: Any,
        priority: int,
        reserved_at_ms: int,
        expires_at_ms: int,
    ) -> dict[str, Any]:
        """Atomically reserve a Pi attempt for a discourse episode.

        Reservations are represented as ordinary meeting outbox events so they
        survive a process restart without another schema migration. The
        transaction replays the current reservation state before deciding, which
        prevents two independent workers from both starting the same episode.
        """

        meeting_id = _required(meeting_id, "meeting_id")
        job_id = _required(job_id, "job_id")
        reservation_id = _required(reservation_id, "reservation_id")
        if len(reservation_id) > 256:
            raise ValueError("reservation_id must be at most 256 characters")
        normalized_episode_ids = self._realtime_provider_reservation_ids(
            episode_ids,
            field="episode_ids",
        )
        normalized_candidate_keys = self._realtime_provider_reservation_ids(
            candidate_keys,
            field="candidate_keys",
        )
        normalized_episode_descriptors = self._provider_episode_descriptors(
            episode_descriptors, normalized_episode_ids,
        )
        normalized_priority, normalized_reserved_at_ms, normalized_expires_at_ms = self._provider_priority_and_window(
            normalized_episode_ids, normalized_candidate_keys, priority, reserved_at_ms, expires_at_ms,
        )

        requested_payload = {
            "reservation_id": reservation_id,
            "job_id": job_id,
            "episode_ids": normalized_episode_ids,
            "episode_descriptors": normalized_episode_descriptors,
            "candidate_keys": normalized_candidate_keys,
            "priority": normalized_priority,
            "reserved_at_ms": normalized_reserved_at_ms,
            "expires_at_ms": normalized_expires_at_ms,
            "status": "reserved",
        }

        return self._reserve_validated_provider_attempt(
            meeting_id, normalized_reserved_at_ms, reservation_id, job_id, normalized_priority,
            requested_payload, normalized_expires_at_ms, normalized_episode_ids,
            normalized_candidate_keys, normalized_episode_descriptors,
        )

    def _provider_episode_descriptors(self, episode_descriptors, normalized_episode_ids):
        if episode_descriptors is None:
            normalized_episode_descriptors: list[dict[str, Any]] = []
        elif isinstance(episode_descriptors, Mapping) or isinstance(
            episode_descriptors, (str, bytes)
        ):
            raise ValueError("episode_descriptors must be a sequence of objects")
        else:
            try:
                raw_episode_descriptors = list(episode_descriptors)
            except TypeError as exc:
                raise ValueError(
                    "episode_descriptors must be a sequence of objects"
                ) from exc
            normalized_episode_descriptors = []
            for raw_descriptor in raw_episode_descriptors:
                descriptor = _normalized_coach_episode_descriptor(raw_descriptor)
                if descriptor is None:
                    raise ValueError("episode_descriptors contains an invalid descriptor")
                if descriptor["episode_id"] not in normalized_episode_ids:
                    raise ValueError(
                        "episode_descriptors must reference one of episode_ids"
                    )
                if descriptor not in normalized_episode_descriptors:
                    normalized_episode_descriptors.append(descriptor)
            normalized_episode_descriptors.sort(
                key=lambda item: (item["episode_id"], item["episode_anchor_start_ms"])
            )
        return normalized_episode_descriptors

    def _provider_priority_and_window(
        self, normalized_episode_ids, normalized_candidate_keys, priority, reserved_at_ms, expires_at_ms,
    ):
        if not normalized_episode_ids and not normalized_candidate_keys:
            raise ValueError("a realtime Provider reservation needs an episode or candidate key")
        if isinstance(priority, bool):
            raise ValueError("priority must be an integer")
        try:
            normalized_priority = int(priority)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("priority must be an integer") from exc
        if normalized_priority < 0:
            raise ValueError("priority must be non-negative")
        normalized_reserved_at_ms = max(0, int(reserved_at_ms))
        normalized_expires_at_ms = max(0, int(expires_at_ms))
        if normalized_expires_at_ms <= normalized_reserved_at_ms:
            raise ValueError("expires_at_ms must be after reserved_at_ms")
        if normalized_expires_at_ms - normalized_reserved_at_ms > MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS:
            raise ValueError(
                f"realtime Provider reservation TTL must be at most {MAX_REALTIME_PROVIDER_RESERVATION_TTL_MS}ms"
            )
        return normalized_priority, normalized_reserved_at_ms, normalized_expires_at_ms

    def _existing_provider_reservation_result(self, existing, job_id, normalized_priority):
        if existing is not None:
            if str(existing.get("job_id") or "") != job_id:
                raise ValueError("reservation_id is already owned by another job")
            try:
                existing_priority = int(existing.get("priority") or 0)
            except (TypeError, ValueError, OverflowError):
                existing_priority = 0
            # A retry of the same job is idempotent. A higher-priority
            # retry is allowed to replace the payload and extend its TTL.
            if normalized_priority <= existing_priority:
                return {
                    **dict(existing),
                    "reserved": True,
                    "idempotent": True,
                    "conflict": None,
                }
        return None

    def _assign_provider_attempt_fence_locked(
        self, meeting_id, reservation_id, requested_payload, job_id, normalized_reserved_at_ms,
        normalized_expires_at_ms,
    ):
        # Allocate a new lifecycle fence only after the idempotent retry
        # path above. This keeps retries stable while ensuring a TTL reuse
        # (or a higher-priority replacement) cannot share the old token.
        attempt_generation = self._next_realtime_provider_attempt_generation_locked(
            meeting_id,
            reservation_id,
        )
        requested_payload.update(
            {
                "attempt_generation": attempt_generation,
                "attempt_token": self._realtime_provider_attempt_token(
                    meeting_id=meeting_id,
                    reservation_id=reservation_id,
                    job_id=job_id,
                    attempt_generation=attempt_generation,
                    reserved_at_ms=normalized_reserved_at_ms,
                    expires_at_ms=normalized_expires_at_ms,
                ),
            }
        )

    def _existing_provider_job_result(self, active, reservation_id, job_id):
        for other_id, other in active.items():
            if other_id == reservation_id:
                continue
            if str(other.get("job_id") or "") == job_id:
                return {
                    **dict(other),
                    "reserved": True,
                    "idempotent": True,
                    "conflict": None,
                }
        return None

    def _supersede_retried_provider_reservation(self, existing, superseded, reservation_id):
        if existing is not None:
            # This is a higher-priority retry of the same reservation id.
            # Emit an explicit finish before the replacement reserve event
            # so replay can distinguish both lifecycles.
            superseded.append(
                {
                    "reservation_id": reservation_id,
                    "job_id": str(existing.get("job_id") or ""),
                    "priority": int(existing.get("priority") or 0),
                    "attempt_generation": existing.get("attempt_generation"),
                    "attempt_token": existing.get("attempt_token"),
                }
            )

    def _provider_reservation_overlap_inputs(self, other, normalized_episode_descriptors):
        other_episodes = {
            str(item).strip()
            for item in (other.get("episode_ids") or [])
            if str(item).strip()
        }
        other_candidates = {
            str(item).strip()
            for item in (other.get("candidate_keys") or [])
            if str(item).strip()
        }
        other_descriptors = [
            descriptor
            for raw_descriptor in (other.get("episode_descriptors") or [])
            if (
                descriptor := _normalized_coach_episode_descriptor(
                    raw_descriptor
                )
            )
            is not None
        ]
        descriptors_overlap = any(
            _coach_episode_descriptors_are_contiguous(requested, existing)
            for requested in normalized_episode_descriptors
            for existing in other_descriptors
        )
        return other_episodes, other_candidates, descriptors_overlap

    def _collect_provider_reservation_conflicts(
        self, active, reservation_id, normalized_episode_descriptors, requested_episodes,
        requested_candidates, normalized_priority, requested_payload, superseded,
    ):
        for other_id, other in active.items():
            if other_id == reservation_id:
                continue
            other_episodes, other_candidates, descriptors_overlap = self._provider_reservation_overlap_inputs(
                other, normalized_episode_descriptors,
            )
            if not (
                requested_episodes.intersection(other_episodes)
                or requested_candidates.intersection(other_candidates)
                or descriptors_overlap
            ):
                continue
            try:
                other_priority = int(other.get("priority") or 0)
            except (TypeError, ValueError, OverflowError):
                other_priority = 0
            if other_priority >= normalized_priority:
                return {
                    **requested_payload,
                    "reserved": False,
                    "idempotent": False,
                    "reason": "realtime_provider_episode_reserved",
                    "conflict": {
                        "reservation_id": other_id,
                        "job_id": str(other.get("job_id") or ""),
                        "priority": other_priority,
                        "expires_at_ms": other.get("expires_at_ms"),
                    },
                }
            superseded.append(
                {
                    "reservation_id": other_id,
                    "job_id": str(other.get("job_id") or ""),
                    "priority": other_priority,
                    "attempt_generation": other.get("attempt_generation"),
                    "attempt_token": other.get("attempt_token"),
                }
            )
        return None

    def _record_superseded_provider_attempts_locked(
        self, superseded, reservation_id, meeting_id, normalized_reserved_at_ms, job_id,
    ):
        # A stronger candidate may upgrade the episode. Finish lower
        # priority reservations in this same transaction before publishing
        # the new reservation event.
        for other in superseded:
            old_id = str(other["reservation_id"])
            finish_reason = f"superseded_by:{reservation_id}"
            finish_key_digest = hashlib.sha256(
                "\x1f".join(
                    (
                        old_id,
                        finish_reason,
                        str(other.get("attempt_generation") or ""),
                        str(other.get("attempt_token") or ""),
                    )
                ).encode("utf-8")
            ).hexdigest()[:24]
            self._append_event_locked(
                meeting_id=meeting_id,
                event_type=REALTIME_PROVIDER_RESERVATION_FINISHED_EVENT_TYPE,
                aggregate_type="realtime_provider_reservation",
                aggregate_id=old_id,
                occurred_at_ms=normalized_reserved_at_ms,
                idempotency_key=f"realtime_provider.reservation_finished:{old_id}:{finish_key_digest}",
                payload={
                    "reservation_id": old_id,
                    "job_id": str(other["job_id"]),
                    "status": "superseded",
                    "reason": finish_reason,
                    "superseded_by": reservation_id,
                    "finished_at_ms": normalized_reserved_at_ms,
                    **(
                        {"attempt_generation": other["attempt_generation"]}
                        if other.get("attempt_generation") is not None
                        else {}
                    ),
                    **(
                        {"attempt_token": other["attempt_token"]}
                        if other.get("attempt_token")
                        else {}
                    ),
                },
                correlation_id=job_id,
                causation_id=reservation_id,
            )

    def _record_provider_attempt_locked(
        self, requested_payload, meeting_id, reservation_id, normalized_reserved_at_ms, job_id,
    ):
        payload_digest = hashlib.sha256(_json_dump(requested_payload).encode("utf-8")).hexdigest()[:24]
        self._append_event_locked(
            meeting_id=meeting_id,
            event_type=REALTIME_PROVIDER_RESERVATION_EVENT_TYPE,
            aggregate_type="realtime_provider_reservation",
            aggregate_id=reservation_id,
            occurred_at_ms=normalized_reserved_at_ms,
            idempotency_key=f"realtime_provider.reservation:{reservation_id}:{payload_digest}",
            payload=requested_payload,
            correlation_id=meeting_id,
            causation_id=job_id,
        )

    def _reserve_validated_provider_attempt(
        self, meeting_id, normalized_reserved_at_ms, reservation_id, job_id, normalized_priority,
        requested_payload, normalized_expires_at_ms, normalized_episode_ids, normalized_candidate_keys,
        normalized_episode_descriptors,
    ):
        with self._write_transaction():
            self._raise_if_tombstoned_locked(meeting_id)
            if self._conn.execute("SELECT 1 FROM meetings WHERE id = ?", (meeting_id,)).fetchone() is None:
                raise KeyError(f"meeting not found: {meeting_id}")
            now_ms = normalized_reserved_at_ms
            active = self._active_realtime_provider_reservations_locked(
                meeting_id,
                now_ms=now_ms,
            )
            existing = active.get(reservation_id)
            early_result = self._existing_provider_reservation_result(
                existing, job_id, normalized_priority,
            )
            if early_result is not None:
                return early_result

            self._assign_provider_attempt_fence_locked(
                meeting_id, reservation_id, requested_payload, job_id, normalized_reserved_at_ms,
                normalized_expires_at_ms,
            )

            early_result = self._existing_provider_job_result(active, reservation_id, job_id)
            if early_result is not None:
                return early_result
            requested_episodes = set(normalized_episode_ids)
            requested_candidates = set(normalized_candidate_keys)
            superseded: list[dict[str, Any]] = []
            self._supersede_retried_provider_reservation(existing, superseded, reservation_id)
            early_result = self._collect_provider_reservation_conflicts(
                active, reservation_id, normalized_episode_descriptors, requested_episodes,
                requested_candidates, normalized_priority, requested_payload, superseded,
            )
            if early_result is not None:
                return early_result

            self._record_superseded_provider_attempts_locked(
                superseded, reservation_id, meeting_id, normalized_reserved_at_ms, job_id,
            )

            self._record_provider_attempt_locked(
                requested_payload, meeting_id, reservation_id, normalized_reserved_at_ms, job_id,
            )
        return {
            **requested_payload,
            "reserved": True,
            "idempotent": False,
            "conflict": None,
        }
