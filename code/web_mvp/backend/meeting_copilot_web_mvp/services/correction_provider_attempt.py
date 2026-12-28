from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import replace
from typing import Any

from meeting_copilot_web_mvp import asr_correct, llm_service, realtime_transcript_correction
from meeting_copilot_web_mvp import metrics as _metrics

from .app_constants import REALTIME_CORRECTION_PROVIDER_TIMEOUT_SECONDS
from .correction_audit import (
    RealtimeCorrectionPostResponseError,
    RealtimeCorrectionProviderError,
    _correction_original_evidence_hashes,
    _realtime_correction_provider_error_code,
    _safe_returned_correction_usage,
)


class _CorrectionProviderAttempt:
    indexed_batch: Any
    failed_batch_hashes: dict[str, str]
    abort_handle: Any
    response_received: bool
    returned_usage: dict[str, int]
    usage_known: bool
    usage_recorded: bool
    usage_recording_attempted: bool
    post_response_stage: str
    usage: dict[str, int]
    corrected_batch: Any
    confirmed_terms: Any
    read_only_context: Any
    degraded: bool


class CorrectionProviderAttemptMixin:
    def _prepare_owned_correction_attempt(self, batch):
        batch.gate = dict(batch.claim_result["gate"])
        batch.segment_ids = list(batch.claim_result["segment_ids"])
        batch.final_events = list(batch.claim_result["final_events"])
        batch.retry_count = max(0, int(batch.claim_result["retry_count"] or 0))
        batch.final_events = realtime_transcript_correction.final_events_for_segment_ids(
            batch.record, batch.segment_ids
        )
        attempt = _CorrectionProviderAttempt()
        attempt.indexed_batch = realtime_transcript_correction.encode_indexed_batch(batch.final_events)
        # Freeze the exact request targets before any await. New finals or
        # repairs arriving during transport cannot widen a failed batch.
        attempt.failed_batch_hashes = _correction_original_evidence_hashes(batch.final_events)
        return attempt

    def _prepare_correction_provider_input(self, attempt, session_id, batch):
        attempt.confirmed_terms = self._remembered_terms(session_id)
        term_options = {"confirmed_terms": attempt.confirmed_terms} if attempt.confirmed_terms else {}
        attempt.read_only_context = realtime_transcript_correction.readonly_correction_context(
            batch.record, batch.segment_ids
        )
        if attempt.read_only_context:
            term_options["read_only_context"] = attempt.read_only_context
        correction_config = replace(
            batch.config,
            timeout_seconds=min(
                batch.config.timeout_seconds,
                REALTIME_CORRECTION_PROVIDER_TIMEOUT_SECONDS,
            ),
            max_retries=0,
        )
        return term_options, correction_config

    async def _request_correction_provider(self, provider_runner, correction_config, attempt, term_options):
        if provider_runner is None:
            async_provider_client = llm_service.AsyncHttpxLlmClient(
                client=self._provider_client_for_lane("correction"),
                api_style=correction_config.api_style,
            )
            try:
                attempt.corrected_batch, attempt.usage, attempt.degraded = await asr_correct.async_correct_transcript(
                    attempt.indexed_batch,
                    correction_config,
                    client=async_provider_client,
                    abort=attempt.abort_handle,
                    raise_on_failure=True,
                    **term_options,
                )
                attempt.response_received = True
                attempt.returned_usage, attempt.usage_known = _safe_returned_correction_usage(attempt.usage)
                attempt.usage = attempt.returned_usage
                attempt.post_response_stage = "client_cleanup"
            finally:
                await async_provider_client.aclose()
        else:
            legacy_result = provider_runner(
                attempt.indexed_batch,
                correction_config,
                raise_on_failure=True,
                **term_options,
            )
            if inspect.isawaitable(legacy_result):
                legacy_result = await legacy_result
            attempt.corrected_batch, attempt.usage, attempt.degraded = legacy_result
            attempt.response_received = True
            attempt.returned_usage, attempt.usage_known = _safe_returned_correction_usage(attempt.usage)
            attempt.usage = attempt.returned_usage

    def _account_correction_provider_result(self, attempt, batch, session_id):
        attempt.post_response_stage = "result_validation"
        if attempt.degraded:
            raise RuntimeError("strict realtime correction returned a degraded fallback")
        # A complete Provider response proves transport availability
        # even when later content/terminology/revision checks reject it.
        attempt.post_response_stage = "availability_recording"
        batch.availability_permit.record_success()
        # This paid response belongs in the ledger even when current
        # terminology subsequently makes its text unsafe to publish.
        attempt.post_response_stage = "usage_recording"
        attempt.usage_recording_attempted = True
        self._record_llm_usage(
            session_id,
            purpose="realtime_transcript_correction",
            config=batch.config,
            usage=attempt.returned_usage,
        )
        attempt.usage_recorded = attempt.usage_known and not batch.config.is_mock
        attempt.post_response_stage = "terminology_validation"
        if attempt.confirmed_terms and self._remembered_terms(session_id) != attempt.confirmed_terms:
            attempt.post_response_stage = "terminology_changed"
            raise RuntimeError("confirmed terminology changed during correction; original preserved")

    def _apply_failed_batch_targets(self, latest, attempt, batch, terminal_failure_threshold):
        existing = dict(latest.get("realtime_transcript_correction") or {})
        failure_counts = {
            str(segment_id): max(0, int(count or 0))
            for segment_id, count in dict(existing.get("failure_counts") or {}).items()
        }
        if not attempt.response_received:
            for segment_id in batch.segment_ids:
                failure_counts[segment_id] = failure_counts.get(segment_id, 0) + 1
        terminal_failed_segment_ids = sorted(
            set(existing.get("terminal_failed_segment_ids") or []).union(
                batch.segment_ids
                if attempt.response_received
                else [segment_id for segment_id, count in failure_counts.items() if count >= terminal_failure_threshold]
            )
        )
        failed = realtime_transcript_correction.apply_revision_events(
            latest,
            [],
            status={
                "status": "local_post_response_failed"
                if attempt.response_received
                else "provider_failed_terminal"
                if terminal_failed_segment_ids
                else "provider_error",
                "last_source": "fallback_batch",
                "failure_counts": failure_counts,
                "failed_segment_ids": sorted(set(failure_counts).union(terminal_failed_segment_ids)),
                "terminal_failed_segment_ids": terminal_failed_segment_ids,
                "processed_segment_ids": sorted(
                    set(existing.get("processed_segment_ids") or []).union(terminal_failed_segment_ids)
                ),
            },
        )
        return terminal_failed_segment_ids, failed

    def _set_failure_audit_details(self, audited, batch, attempt, terminal_failed_segment_ids, timeout_origin):
        audited_status = dict(audited["realtime_transcript_correction"])
        audits = [dict(item) for item in audited_status.get("batch_audits") or []]
        for audit in audits:
            if audit.get("batch_id") == batch.batch_id:
                audit.update(
                    {
                        "target_evidence_hashes": dict(attempt.failed_batch_hashes),
                        "terminal_segment_ids": sorted(
                            set(batch.segment_ids).intersection(terminal_failed_segment_ids)
                        ),
                        "provider_timeout_origin": timeout_origin
                        if timeout_origin in {"pool", "connect", "read", "write"}
                        else "unknown",
                        "usage_known": attempt.usage_known if attempt.response_received else False,
                        "known_usage_fields": sorted(attempt.returned_usage) if attempt.response_received else [],
                        "usage_recorded": attempt.usage_recorded,
                        "failure_stage": "local_post_response" if attempt.response_received else "provider_transport",
                        "local_error_stage": attempt.post_response_stage if attempt.response_received else None,
                        "provider_outcome": "success" if attempt.response_received else "failed",
                    }
                )
        audited_status["batch_audits"] = audits
        return {**audited, "realtime_transcript_correction": audited_status}

    def _persist_provider_failure(
        self,
        attempt,
        batch,
        terminal_failure_threshold,
        completed_at_ms,
        provider_error_code,
        timeout_origin,
        session_id,
    ):
        def commit_provider_failure(latest: dict[str, Any]) -> dict[str, Any]:
            terminal_failed_segment_ids, failed = self._apply_failed_batch_targets(
                latest,
                attempt,
                batch,
                terminal_failure_threshold,
            )
            audited = realtime_transcript_correction.commit_batch_audit(
                failed,
                batch_id=batch.batch_id,
                status="local_post_response_failed" if attempt.response_received else "provider_failed",
                completed_at_ms=completed_at_ms,
                usage=attempt.returned_usage if attempt.response_received else {},
                error_code=provider_error_code,
                **batch.audit_metadata,
                degraded=True,
                fallback=True,
                retry=batch.retry_count > 0,
            )
            return self._set_failure_audit_details(
                audited,
                batch,
                attempt,
                terminal_failed_segment_ids,
                timeout_origin,
            )

        failed_record = self.asr_live_repo.update(session_id, commit_provider_failure)
        return failed_record

    def _record_correction_provider_failure(self, attempt, batch, exc, session_id):
        if not attempt.response_received:
            batch.availability_permit.record_failure(exc)
        completed_at_ms = int(time.time() * 1_000)
        if attempt.response_received and not attempt.usage_recording_attempted:
            # Cleanup/local availability failures can occur immediately
            # after a response. Account it once, never blindly repeat
            # a possibly committed non-idempotent ledger write.
            attempt.usage_recording_attempted = True
            try:
                self._record_llm_usage(session_id, purpose="realtime_transcript_correction",
                                  config=batch.config, usage=attempt.returned_usage)
                attempt.usage_recorded = attempt.usage_known and not batch.config.is_mock
            except Exception:
                attempt.post_response_stage = "usage_recording"
        provider_retryable = not attempt.response_received and bool(getattr(exc, "retryable", False))
        terminal_failure_threshold = 2 if provider_retryable else 1
        provider_error_code = (
            "correction_usage_record_failed" if attempt.post_response_stage == "usage_recording"
            else "correction_terminology_changed_after_response" if attempt.post_response_stage == "terminology_changed"
            else "correction_post_response_failed"
        ) if attempt.response_received else _realtime_correction_provider_error_code(exc)
        timeout_origin = str(getattr(exc, "timeout_origin", "unknown") or "unknown")

        failed_record = self._persist_provider_failure(
            attempt, batch, terminal_failure_threshold, completed_at_ms, provider_error_code, timeout_origin,
            session_id,
        )
        failed_status = dict(failed_record.get("realtime_transcript_correction") or {})
        terminal_segment_ids = set(failed_status.get("terminal_failed_segment_ids") or [])
        failed_batch = {
            "batch_id": batch.batch_id, "error_class": provider_error_code,
            "expected_evidence_hashes": dict(attempt.failed_batch_hashes),
            "terminal_segment_ids": sorted(set(batch.segment_ids).intersection(terminal_segment_ids)),
            "completed_at_ms": completed_at_ms,
        }
        if attempt.response_received:
            raise RealtimeCorrectionPostResponseError(
                durable_error_class=provider_error_code, failed_batch=failed_batch,
            ) from exc
        raise RealtimeCorrectionProviderError(
            retryable=(provider_retryable and not set(batch.segment_ids).issubset(terminal_segment_ids)),
            durable_error_class=provider_error_code,
            failed_batch=failed_batch,
        ) from exc

    async def _execute_owned_correction_provider(self, attempt, session_id, batch, provider_runner):
        _metrics.metrics.inc("llm_calls", 1)
        attempt.abort_handle = llm_service.ProviderAbortHandle()
        attempt.response_received = False
        attempt.returned_usage: dict[str, int] = {}
        attempt.usage_known = False
        attempt.usage_recorded = False
        attempt.usage_recording_attempted = False
        attempt.post_response_stage = "response"
        try:
            term_options, correction_config = self._prepare_correction_provider_input(attempt, session_id, batch)
            await self._request_correction_provider(provider_runner, correction_config, attempt, term_options)
            self._account_correction_provider_result(attempt, batch, session_id)
        except asyncio.CancelledError:
            # A durable supersede/deadline cancellation must not release
            # the shared Provider lease until the async transport confirms
            # that its local request context has unwound. This is a local
            # ACK, not a claim that the remote gateway stopped billing.
            attempt.abort_handle.request_abort("job_cancelled")
            try:
                await asyncio.shield(attempt.abort_handle.wait_abort_ack(timeout=1.0))
            except (asyncio.CancelledError, TimeoutError):
                pass
            raise
        except Exception as exc:
            self._record_correction_provider_failure(attempt, batch, exc, session_id)
