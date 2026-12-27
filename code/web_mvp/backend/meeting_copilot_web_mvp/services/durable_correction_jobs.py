from __future__ import annotations

import inspect
import time
from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import correction_budget_policy, llm_service, realtime_transcript_correction
from meeting_copilot_web_mvp.v2_persistence import transcript_evidence_hash

from ..schemas.sessions import _DurableCorrectionRequest
from .app_constants import REALTIME_CORRECTION_MAX_PRIORITY_WAIT_MS, _log
from .correction_audit import (
    CorrectionBatchDeferred,
    CorrectionLaneCapacityDeferred,
    CorrectionProviderTerminalDegraded,
    CorrectionResultRejected,
    ProviderRuntimeNotConfiguredDeferred,
    RealtimeCorrectionPostResponseError,
    RealtimeCorrectionProviderError,
    _audited_terminal_correction_batch,
    _realtime_correction_blocker_error_code,
)
from .correction_projection import _commit_v2_transcript_revisions


class DurableCorrectionJobsMixin:
    async def _default_v2_correction_job_handler_async(
        self,
        job: dict[str, Any],
        *,
        run_once: Any,
    ) -> dict[str, Any]:
        # A durable correction row is created together with every final, even
        # when the user has disabled L2 correction. Treat that row as a
        # successful no-op before consulting Provider configuration or billing
        # gates; otherwise a disabled feature can incorrectly fail the whole
        # meeting job set (and can never be enabled in a provider-less test).
        correction_enabled = bool(self._current_settings()["asr"]["l2_correction_enabled"])
        if not correction_enabled:
            return self._disabled_correction_job_result(job)

        # An old queue anchor may already have exhausted its actual batch
        # budget. Settle it locally before choosing another unrelated batch.
        # This is a shared failed result, never a successful model check.
        previous = self._settle_previous_correction_batch(job)
        if previous is not None:
            return previous

        self._defer_correction_for_realtime_priority(job)

        self._check_correction_job_provider_budget(job)
        force = self._should_force_correction_job(job)
        result = await self._invoke_durable_correction(run_once, job, force)
        if not result.get("called") and (result.get("gate") or {}).get("reason") == "correction_lane_at_capacity":
            # The durable job must remain retryable. Completing it here would
            # lose the correction because the next ASR final may never arrive
            # to enqueue another batch.
            raise CorrectionLaneCapacityDeferred()
        persisted_revisions, unchanged_evidence_hashes = self._persisted_correction_targets(job)
        reconciliation, gate, satisfied_segment_ids = self._commit_durable_correction_batch(
            job,
            persisted_revisions,
            result,
            unchanged_evidence_hashes,
        )
        self._assert_correction_job_evaluated(gate, satisfied_segment_ids, result, job)
        self._mark_v2_job_stage(
            job,
            "validated",
            attributes={
                "provider_revision_count": len(result.get("transcript_revisions") or []),
                "reconciled_revision_count": reconciliation["revision_count"],
            },
        )
        if reconciliation["event_count"]:
            self._mark_v2_job_stage(
                job,
                "event_emitted",
                attributes={"event_count": reconciliation["event_count"]},
            )
        return self._bounded_v2_correction_job_output(job, result, reconciliation)

    def _disabled_correction_job_result(self, job):
        return self._bounded_v2_correction_job_output(
            job,
            {
                "session_id": str(job["meeting_id"]),
                "called": False,
                "gate": {
                    "eligible": False,
                    "reason": "disabled_by_setting",
                },
                "status": {"status": "disabled_by_setting"},
                "revision_count": 0,
                "transcript_revisions": [],
                "no_revision_segment_ids": [],
            },
            {
                "revision_count": 0,
                "event_count": 0,
                "segment_ids": [],
                "superseded_job_count": 0,
            },
        )

    def _settle_previous_correction_batch(self, job):
        if self.v2_persistence is not None:
            try:
                previous_record = self.asr_live_repo.get(str(job["meeting_id"]))
            except KeyError:
                previous_record = {}
            previous_batch = _audited_terminal_correction_batch(
                previous_record,
                str(job.get("evidence_segment_id") or ""),
            )
            if previous_batch is not None:
                reconciliation = self.v2_persistence.reconcile_terminal_correction_batch(
                    meeting_id=str(job["meeting_id"]),
                    **previous_batch,
                    causation_job_id=str(job["id"]),
                    expected_lease_owner=job.get("lease_owner"),
                    now_ms=time.time_ns() // 1_000_000,
                )
                if str(job.get("evidence_segment_id") or "") in reconciliation["segment_ids"]:
                    return self._bounded_v2_correction_job_output(
                        job,
                        {
                            "session_id": str(job["meeting_id"]),
                            "called": False,
                            "gate": {"reason": "terminal_batch_already_audited"},
                            "status": {
                                "status": "failed_preserved_original",
                                "terminal_failed_segment_ids": reconciliation["segment_ids"],
                            },
                        },
                        reconciliation,
                    )

    def _check_correction_job_provider_budget(self, job):
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise ProviderRuntimeNotConfiguredDeferred()
        config = llm_service.correction_config(config)
        correction_pricing = correction_budget_policy.correction_pricing_decision(is_mock=config.is_mock)
        if not correction_pricing.allowed:
            _log.warning(
                "meeting.v2.correction.disabled",
                meeting_id=str(job["meeting_id"]),
                job_id=str(job["id"]),
                reason=correction_pricing.reason,
                pricing_mode=correction_pricing.pricing_mode,
            )
            raise CorrectionProviderTerminalDegraded(str(correction_pricing.reason))
        try:
            self._enforce_llm_budget(
                str(job["meeting_id"]),
                purpose="realtime_transcript_correction",
                config=config,
            )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            if exc.status_code == 429 and detail.get("error") == "llm_budget_exceeded":
                _log.warning(
                    "meeting.v2.correction.disabled",
                    meeting_id=str(job["meeting_id"]),
                    job_id=str(job["id"]),
                    reason="budget_exhausted",
                )
                raise CorrectionProviderTerminalDegraded("correction_provider_budget_exhausted") from None
            raise

    def _should_force_correction_job(self, job):
        meeting_ended = str(job.get("idempotency_key") or "").endswith("meeting.ended")
        if not meeting_ended and self.v2_persistence is not None:
            try:
                meeting_ended = self.v2_persistence.get_meeting(str(job["meeting_id"])).get("state") == "ended"
            except KeyError:
                meeting_ended = False
        correction_age_ms = max(
            0,
            time.time_ns() // 1_000_000 - int(job.get("created_at_ms") or 0),
        )
        force = (
            meeting_ended
            or int(job.get("attempts") or 0) > 1
            or correction_age_ms >= REALTIME_CORRECTION_MAX_PRIORITY_WAIT_MS
        )
        return force

    async def _invoke_durable_correction(self, run_once, job, force):
        try:
            result = run_once(
                str(job["meeting_id"]),
                _DurableCorrectionRequest(force=force, anchor_segment_id=str(job.get("evidence_segment_id") or "")),
            )
            if inspect.isawaitable(result):
                result = await result
        except HTTPException as exc:
            if (
                isinstance(exc, (RealtimeCorrectionProviderError, RealtimeCorrectionPostResponseError))
                and exc.failed_batch
                and self.v2_persistence is not None
            ):
                failed_batch = exc.failed_batch
                terminal_ids = set(failed_batch.get("terminal_segment_ids") or [])
                expected_hashes = {
                    segment_id: evidence_hash
                    for segment_id, evidence_hash in dict(failed_batch.get("expected_evidence_hashes") or {}).items()
                    if segment_id in terminal_ids
                }
                if expected_hashes:
                    self.v2_persistence.reconcile_terminal_correction_batch(
                        meeting_id=str(job["meeting_id"]),
                        batch_id=str(failed_batch["batch_id"]),
                        error_class=str(failed_batch["error_class"]),
                        expected_evidence_hashes=expected_hashes,
                        completed_at_ms=int(failed_batch["completed_at_ms"]),
                        causation_job_id=str(job["id"]),
                        expected_lease_owner=job.get("lease_owner"),
                        now_ms=time.time_ns() // 1_000_000,
                    )
            blocker_error_code = _realtime_correction_blocker_error_code(exc)
            if blocker_error_code:
                _log.warning(
                    "meeting.v2.correction.blocked",
                    meeting_id=str(job["meeting_id"]),
                    job_id=str(job["id"]),
                    reason=blocker_error_code,
                )
                # ASR eligibility is a local terminal gate for this durable
                # job. Retrying cannot improve the already-persisted evidence;
                # the original transcript remains available for later repair.
                raise CorrectionProviderTerminalDegraded(blocker_error_code) from None
            if exc.status_code in {422, 503} and llm_service.LlmConfig.from_env() is None:
                raise ProviderRuntimeNotConfiguredDeferred() from None
            raise
        return result

    def _persisted_correction_targets(self, job):
        correction_record = self._get_asr_live_record_for_derivation(str(job["meeting_id"]))
        persisted_revisions = [
            dict(event)
            for event in (correction_record.get("events") or [])
            if event.get("event_type") == "transcript_revision"
        ]
        persisted_correction = dict(correction_record.get("realtime_transcript_correction") or {})
        verified_unchanged_ids = set(persisted_correction.get("processed_segment_ids") or [])
        for field in (
            "revised_segment_ids",
            "failed_segment_ids",
            "rejected_segment_ids",
            "terminal_failed_segment_ids",
            "skipped_segment_ids",
        ):
            verified_unchanged_ids.difference_update(persisted_correction.get(field) or [])
        # A batch may check later checkpoints than its original job anchor.
        # Replay only audited unchanged results once this job's input seq covers
        # them, and require the unchanged source hash rather than marking every
        # processed neighbour checked.
        unchanged_evidence_hashes = {}
        for event in correction_record.get("events") or []:
            if event.get("event_type") not in {"final", "transcript_final"}:
                continue
            payload = event.get("payload") or {}
            segment_id = str(payload.get("segment_id") or event.get("segment_id") or "")
            original_text = str(
                payload.get("normalized_text") or payload.get("text") or event.get("text") or ""
            ).strip()
            if segment_id in verified_unchanged_ids and original_text:
                unchanged_evidence_hashes[segment_id] = transcript_evidence_hash(segment_id, original_text)
        return persisted_revisions, unchanged_evidence_hashes

    def _commit_durable_correction_batch(self, job, persisted_revisions, result, unchanged_evidence_hashes):
        reconciliation = (
            _commit_v2_transcript_revisions(
                self.v2_persistence,
                meeting_id=str(job["meeting_id"]),
                causation_job_id=str(job["id"]),
                revisions=[
                    *persisted_revisions,
                    *[dict(item) for item in result.get("transcript_revisions") or []],
                ],
                max_input_transcript_seq=int(job["input_transcript_seq"]),
                now_ms=time.time_ns() // 1_000_000,
            )
            if self.v2_persistence is not None
            else {"revision_count": 0, "event_count": 0, "segment_ids": []}
        )
        gate = dict(result.get("gate") or {})
        no_change_segment_ids = (
            self.v2_persistence.mark_correction_segments_no_change(
                meeting_id=str(job["meeting_id"]),
                segment_ids=[
                    str(segment_id)
                    for segment_id in set(result.get("no_revision_segment_ids") or []).union(unchanged_evidence_hashes)
                ],
                max_input_transcript_seq=int(job["input_transcript_seq"]),
                now_ms=time.time_ns() // 1_000_000,
                expected_evidence_hashes=unchanged_evidence_hashes,
            )
            if self.v2_persistence is not None
            else []
        )
        satisfied_segment_ids = sorted(set(reconciliation["segment_ids"]).union(no_change_segment_ids))
        superseded_job_count = (
            self.v2_persistence.supersede_correction_jobs(
                meeting_id=str(job["meeting_id"]),
                segment_ids=satisfied_segment_ids,
                except_job_id=str(job["id"]),
                now_ms=time.time_ns() // 1_000_000,
            )
            if self.v2_persistence is not None
            else 0
        )
        reconciliation = {
            **reconciliation,
            "superseded_job_count": superseded_job_count,
        }
        return reconciliation, gate, satisfied_segment_ids

    def _assert_correction_job_evaluated(self, gate, satisfied_segment_ids, result, job):
        pending_gate_segment_ids = set(gate.get("segment_ids") or []).difference(satisfied_segment_ids)
        correction_status = dict(result.get("status") or {})
        rejected_segment_ids = (
            set(correction_status.get("failed_segment_ids") or [])
            .union(
                correction_status.get("rejected_segment_ids") or [],
            )
            .difference(satisfied_segment_ids)
        )
        anchor_segment_id = str(job.get("evidence_segment_id") or "")
        if anchor_segment_id in rejected_segment_ids:
            reason = str((correction_status.get("rejection_reasons") or {}).get(anchor_segment_id) or "result_rejected")
            terminal = anchor_segment_id in set(correction_status.get("terminal_failed_segment_ids") or [])
            raise CorrectionResultRejected("correction_" + reason, retryable=not terminal)
        if not result.get("called") and gate.get("reason") == "batch_gate_closed" and pending_gate_segment_ids:
            elapsed_ms = max(0, int(gate.get("elapsed_ms") or 0))
            retry_after_ms = max(
                250,
                realtime_transcript_correction.MIN_INTERVAL_MS - elapsed_ms,
            )
            _log.info(
                "meeting.v2.correction_deferred",
                session_id=str(job["meeting_id"]),
                job_id=str(job["id"]),
                retry_after_ms=retry_after_ms,
            )
            raise CorrectionBatchDeferred(retry_after_ms)
        if (
            str(job.get("idempotency_key") or "").startswith("correction.retry:")
            and anchor_segment_id
            and anchor_segment_id not in satisfied_segment_ids
            and self.v2_persistence is not None
        ):
            anchor = self.v2_persistence.get_transcript_segment(str(job["meeting_id"]), anchor_segment_id)
            if anchor["correction_status"] not in {"changed", "no_change"}:
                raise CorrectionResultRejected("correction_not_evaluated", retryable=True)
