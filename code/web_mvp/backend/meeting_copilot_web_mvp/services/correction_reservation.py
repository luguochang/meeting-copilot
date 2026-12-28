from __future__ import annotations

import time
import uuid
from typing import Any

from meeting_copilot_web_mvp import realtime_transcript_correction


class CorrectionReservationMixin:
    def _read_correction_reservation(self, batch):
        batch.now_wall_clock_ms = int(time.time() * 1_000)
        reservation_decision = realtime_transcript_correction.reservation_action(
            batch.record,
            now_ms=batch.now_wall_clock_ms,
        )
        batch.reservation = dict(reservation_decision.get("reservation") or {})
        batch.reservation_action = str(reservation_decision.get("action") or "none")

    def _reserved_live_correction_response(self, session_id, batch):
        return {
            "session_id": session_id,
            "called": False,
            "gate": {
                "eligible": False,
                "reason": "reservation_in_flight",
                "segment_ids": list(batch.reservation.get("segment_ids") or []),
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            },
            "status": dict(batch.record.get("realtime_transcript_correction") or {}),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    def _expire_live_correction_reservation(self, batch, session_id):
        expired_batch_id = str(batch.reservation.get("batch_id") or "")
        expired_segment_ids = list(batch.reservation.get("segment_ids") or [])

        def commit_expired_terminal(latest: dict[str, Any]) -> dict[str, Any]:
            existing_status = dict(latest.get("realtime_transcript_correction") or {})
            terminal = realtime_transcript_correction.apply_revision_events(
                latest,
                [],
                status={
                    "status": "reservation_expired_terminal",
                    "processed_segment_ids": sorted(
                        set(existing_status.get("processed_segment_ids") or []).union(expired_segment_ids)
                    ),
                    "terminal_failed_segment_ids": sorted(
                        set(existing_status.get("terminal_failed_segment_ids") or []).union(expired_segment_ids)
                    ),
                },
            )
            return realtime_transcript_correction.commit_batch_audit(
                terminal,
                batch_id=expired_batch_id,
                status="expired_terminal",
                completed_at_ms=batch.now_wall_clock_ms,
                usage={},
                **batch.audit_metadata,
                degraded=True,
                fallback=True,
                retry=max(0, int(batch.reservation.get("retry_count") or 0)) > 0,
            )

        updated = self.asr_live_repo.update(session_id, commit_expired_terminal)
        return {
            "session_id": session_id,
            "called": False,
            "gate": {
                "eligible": False,
                "reason": "reservation_expired_terminal",
                "segment_ids": expired_segment_ids,
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            },
            "status": dict(updated.get("realtime_transcript_correction") or {}),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    def _prepare_correction_gate(self, batch, payload):
        if batch.reservation_action == "retry":
            batch.batch_id = str(batch.reservation.get("batch_id") or "")
            batch.segment_ids = list(batch.reservation.get("segment_ids") or [])
            batch.final_events = realtime_transcript_correction.final_events_for_segment_ids(
                batch.record, batch.segment_ids
            )
            batch.gate = {
                "eligible": True,
                "reason": "reservation_retry",
                "final_events": batch.final_events,
                "segment_ids": batch.segment_ids,
                "total_chars": sum(
                    len(
                        str(
                            (event.get("payload") or {}).get("normalized_text")
                            or (event.get("payload") or {}).get("text")
                            or ""
                        )
                    )
                    for event in batch.final_events
                ),
                "elapsed_ms": 0,
                "retry_after_ms": 0,
                "oversized_segment_ids": [],
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            }
            batch.retry_count = max(0, int(batch.reservation.get("retry_count") or 0)) + 1
        else:
            batch.gate = realtime_transcript_correction.eligible_final_batch(
                batch.record,
                force=payload.force,
                anchor_segment_id=batch.anchor_segment_id,
                now_ms=batch.now_wall_clock_ms,
            )
            batch.batch_id = f"rtc_batch_{uuid.uuid4().hex}"
            batch.retry_count = 0
            batch.segment_ids = list(batch.gate.get("segment_ids") or [])
            batch.final_events = list(batch.gate.get("final_events") or [])

    def _record_waiting_correction_gate(self, session_id, batch, payload):
        current_record = self.asr_live_repo.update(
            session_id,
            lambda latest: realtime_transcript_correction.apply_revision_events(
                latest,
                [],
                status={
                    "status": "waiting",
                    "waiting_since_epoch_ms": int(
                        (latest.get("realtime_transcript_correction") or {}).get("waiting_since_epoch_ms")
                        or batch.now_wall_clock_ms
                    ),
                    "skipped_segment_ids": sorted(
                        set(
                            (latest.get("realtime_transcript_correction") or {}).get("skipped_segment_ids") or []
                        ).union(batch.gate.get("oversized_segment_ids") or [])
                    ),
                },
            ),
        )
        batch.gate = realtime_transcript_correction.eligible_final_batch(
            current_record,
            force=payload.force,
            anchor_segment_id=batch.anchor_segment_id,
            now_ms=batch.now_wall_clock_ms,
        )
        return current_record

    def _ineligible_correction_response(self, batch, session_id, payload):
        current_record = batch.record
        if batch.gate.get("reason") == "batch_gate_closed" and batch.gate.get("segment_ids"):
            current_record = self._record_waiting_correction_gate(session_id, batch, payload)
        elif batch.gate.get("oversized_segment_ids"):
            current_record = self.asr_live_repo.update(
                session_id,
                lambda latest: realtime_transcript_correction.apply_revision_events(
                    latest,
                    [],
                    status={
                        "status": "oversized_skipped",
                        "skipped_segment_ids": sorted(
                            set(
                                (latest.get("realtime_transcript_correction") or {}).get("skipped_segment_ids") or []
                            ).union(batch.gate.get("oversized_segment_ids") or [])
                        ),
                    },
                ),
            )
        return {
            "session_id": session_id,
            "called": False,
            "gate": batch.gate,
            "status": dict(
                current_record.get("realtime_transcript_correction")
                or {"policy_version": realtime_transcript_correction.POLICY_VERSION, "status": "waiting"}
            ),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    def _return_changed_correction_claim(self, batch, latest_action, latest_reservation, latest):
        batch.claim_result.update(
            {
                "claimed": False,
                "reason": "reservation_in_flight" if latest_action == "in_flight" else "reservation_changed",
                "reservation": latest_reservation,
            }
        )
        return latest

    def _recover_claimed_correction_gate(self, latest_reservation, latest):
        claimed_segment_ids = list(latest_reservation.get("segment_ids") or [])
        claimed_final_events = realtime_transcript_correction.final_events_for_segment_ids(
            latest,
            claimed_segment_ids,
        )
        claimed_retry_count = max(0, int(latest_reservation.get("retry_count") or 0)) + 1
        claimed_gate = {
            "eligible": True,
            "reason": "reservation_retry",
            "final_events": claimed_final_events,
            "segment_ids": claimed_segment_ids,
            "total_chars": sum(
                len(
                    str(
                        (event.get("payload") or {}).get("normalized_text")
                        or (event.get("payload") or {}).get("text")
                        or ""
                    )
                )
                for event in claimed_final_events
            ),
            "elapsed_ms": 0,
            "retry_after_ms": 0,
            "oversized_segment_ids": [],
            "policy_version": realtime_transcript_correction.POLICY_VERSION,
        }
        return claimed_segment_ids, claimed_final_events, claimed_retry_count, claimed_gate

    def _new_claimed_correction_targets(self, claimed_gate, latest):
        claimed_segment_ids = list(claimed_gate.get("segment_ids") or [])
        claimed_final_events = list(claimed_gate.get("final_events") or [])
        failure_counts = {
            str(segment_id): max(0, int(count or 0))
            for segment_id, count in dict(
                (latest.get("realtime_transcript_correction") or {}).get("failure_counts") or {}
            ).items()
        }
        claimed_retry_count = max(
            (failure_counts.get(segment_id, 0) for segment_id in claimed_segment_ids),
            default=0,
        )
        return claimed_segment_ids, claimed_final_events, claimed_retry_count

    def _begin_claimed_correction_reservation(
        self,
        claimed_final_events,
        claimed_segment_ids,
        batch,
        latest,
        claimed_gate,
        claimed_retry_count,
    ):
        if not claimed_final_events or len(claimed_final_events) != len(claimed_segment_ids):
            batch.claim_result.update(
                {
                    "claimed": False,
                    "reason": "reservation_segments_changed",
                }
            )
            return latest
        batch.claim_result.update(
            {
                "claimed": True,
                "gate": claimed_gate,
                "segment_ids": claimed_segment_ids,
                "final_events": claimed_final_events,
                "retry_count": claimed_retry_count,
            }
        )
        return realtime_transcript_correction.begin_reservation(
            latest,
            batch_id=batch.batch_id,
            segment_ids=claimed_segment_ids,
            now_ms=batch.now_wall_clock_ms,
            retry_count=claimed_retry_count,
        )

    def _claim_current_correction_reservation(self, batch, payload, session_id):
        def claim_latest_reservation(latest: dict[str, Any]) -> dict[str, Any]:
            latest_decision = realtime_transcript_correction.reservation_action(
                latest,
                now_ms=batch.now_wall_clock_ms,
            )
            latest_action = str(latest_decision.get("action") or "none")
            latest_reservation = dict(latest_decision.get("reservation") or {})
            if batch.reservation_action == "retry":
                if latest_action != "retry" or str(latest_reservation.get("batch_id") or "") != batch.batch_id:
                    return self._return_changed_correction_claim(batch, latest_action, latest_reservation, latest)
                (
                    claimed_segment_ids,
                    claimed_final_events,
                    claimed_retry_count,
                    claimed_gate,
                ) = self._recover_claimed_correction_gate(
                    latest_reservation,
                    latest,
                )
            else:
                if latest_action in {"in_flight", "retry", "expired_terminal"}:
                    return self._return_changed_correction_claim(batch, latest_action, latest_reservation, latest)
                claimed_gate = realtime_transcript_correction.eligible_final_batch(
                    latest,
                    force=payload.force,
                    anchor_segment_id=batch.anchor_segment_id,
                    now_ms=batch.now_wall_clock_ms,
                )
                if not claimed_gate.get("eligible"):
                    batch.claim_result.update(
                        {
                            "claimed": False,
                            "reason": str(claimed_gate.get("reason") or "no_unrevised_final"),
                            "gate": claimed_gate,
                        }
                    )
                    return latest
                (
                    claimed_segment_ids,
                    claimed_final_events,
                    claimed_retry_count,
                ) = self._new_claimed_correction_targets(
                    claimed_gate,
                    latest,
                )
            return self._begin_claimed_correction_reservation(
                claimed_final_events,
                claimed_segment_ids,
                batch,
                latest,
                claimed_gate,
                claimed_retry_count,
            )

        batch.record = self.asr_live_repo.update(session_id, claim_latest_reservation)

    def _unowned_correction_response(self, batch, owned_reservation, session_id):
        current_gate = dict(batch.claim_result.get("gate") or {})
        if not current_gate:
            current_gate = {
                "eligible": False,
                "reason": str(batch.claim_result.get("reason") or "reservation_in_flight"),
                "segment_ids": list(owned_reservation.get("segment_ids") or []),
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            }
        return {
            "session_id": session_id,
            "called": False,
            "gate": current_gate,
            "status": dict(batch.record.get("realtime_transcript_correction") or {}),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }
