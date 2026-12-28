from __future__ import annotations

import time
from typing import Any

from meeting_copilot_web_mvp import realtime_transcript_correction

from .derivation_policy import _recompute_asr_semantic_quality


class _CorrectionProjection:
    revisions: list[dict[str, Any]]
    no_revision_segment_ids: list[str]
    rejection_reasons: dict[str, str]
    accepted_segment_ids: list[str]
    rejected_segment_ids: list[str]
    correction_state: str
    decoded: Any
    batch_at_ms: int


class CorrectionResultProjectionMixin:
    def _correction_status_builder(self, projection, batch):
        def correction_status(
            latest: dict[str, Any],
            *,
            state: str,
            rejected_segment_ids: list[str],
            accepted_segment_ids: list[str],
            rejection_reasons: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            existing = dict(latest.get("realtime_transcript_correction") or {})
            existing_revised_segment_ids = set(existing.get("revised_segment_ids") or [])
            failure_counts = {
                str(segment_id): max(0, int(count or 0))
                for segment_id, count in dict(existing.get("failure_counts") or {}).items()
            }
            for segment_id in accepted_segment_ids:
                failure_counts.pop(segment_id, None)
            for segment_id in rejected_segment_ids:
                failure_counts[segment_id] = failure_counts.get(segment_id, 0) + 1
            rejected_ids = set(existing.get("rejected_segment_ids") or [])
            rejected_ids.difference_update(accepted_segment_ids)
            rejected_ids.update(rejected_segment_ids)
            reasons = dict(existing.get("rejection_reasons") or {})
            for segment_id in accepted_segment_ids:
                reasons.pop(segment_id, None)
            reasons.update(rejection_reasons or {})
            effective_state = state
            if (
                failure_counts
                and state in {"completed", "no_revision_needed", "correction_rejected"}
                and (existing_revised_segment_ids or accepted_segment_ids)
            ):
                effective_state = "partially_completed"
            return {
                "status": effective_state,
                "last_batch_at_ms": projection.batch_at_ms,
                "last_batch_wall_clock_ms": batch.now_wall_clock_ms,
                "waiting_since_epoch_ms": batch.now_wall_clock_ms,
                "last_source": "fallback_batch",
                "failure_counts": failure_counts,
                "failed_segment_ids": sorted(failure_counts),
                "rejected_segment_ids": sorted(rejected_ids),
                "rejection_reasons": reasons,
                "terminal_failed_segment_ids": sorted(
                    segment_id for segment_id, count in failure_counts.items() if count >= 2
                ),
                "skipped_segment_ids": sorted(
                    set(existing.get("skipped_segment_ids") or []).union(batch.gate.get("oversized_segment_ids") or [])
                ),
            }

        return correction_status

    def _reject_correction_mapping(self, correction_status, batch, attempt, session_id):
        completed_at_ms = int(time.time() * 1_000)

        def commit_mapping_rejection(latest: dict[str, Any]) -> dict[str, Any]:
            rejected = realtime_transcript_correction.apply_revision_events(
                latest,
                [],
                status=correction_status(
                    latest,
                    state="mapping_rejected",
                    rejected_segment_ids=batch.segment_ids,
                    accepted_segment_ids=[],
                    rejection_reasons={segment_id: "batch_mapping_invalid" for segment_id in batch.segment_ids},
                ),
            )
            return realtime_transcript_correction.commit_batch_audit(
                rejected,
                batch_id=batch.batch_id,
                status="rejected",
                rejection_reasons={segment_id: "batch_mapping_invalid" for segment_id in batch.segment_ids},
                completed_at_ms=completed_at_ms,
                usage=attempt.usage,
                **batch.audit_metadata,
                degraded=bool(attempt.degraded),
                fallback=True,
                retry=batch.retry_count > 0,
            )

        updated = self.asr_live_repo.update(
            session_id,
            commit_mapping_rejection,
        )
        return {
            "session_id": session_id,
            "called": True,
            "gate": batch.gate,
            "status": dict(updated.get("realtime_transcript_correction") or {}),
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    def _project_decoded_correction(self, projection, batch, attempt, session_id):
        projection.revisions: list[dict[str, Any]] = []
        projection.no_revision_segment_ids: list[str] = []
        projection.rejection_reasons: dict[str, str] = {}
        for final_event, corrected_text in zip(batch.final_events, projection.decoded, strict=True):
            final_payload = final_event.get("payload") or {}
            original_text = str(
                final_payload.get("normalized_text")
                or final_payload.get("text")
                or final_event.get("normalized_text")
                or final_event.get("text")
                or ""
            ).strip()
            rejection_reason = realtime_transcript_correction.correction_rejection_reason(original_text, corrected_text)
            if not attempt.degraded and rejection_reason in {"text_unchanged", "format_only"}:
                projection.no_revision_segment_ids.append(
                    str(final_payload.get("segment_id") or final_event.get("segment_id") or "")
                )
                continue
            revision = realtime_transcript_correction.build_revision_event(
                session_id=session_id,
                final_event=final_event,
                corrected_text=corrected_text,
                source="fallback_batch",
                usage=attempt.usage,
                batch_id=batch.batch_id,
            )
            if revision is not None:
                projection.revisions.append(revision)
            elif rejection_reason is None:
                # The local normalizer may reduce a safe spelling edit to
                # the existing canonical text. This is an audited no-op.
                projection.no_revision_segment_ids.append(
                    str(final_payload.get("segment_id") or final_event.get("segment_id") or "")
                )
            else:
                projection.rejection_reasons[
                    str(final_payload.get("segment_id") or final_event.get("segment_id") or "")
                ] = rejection_reason
        projection.accepted_segment_ids = [
            str((revision.get("payload") or {}).get("supersedes_segment_id") or "") for revision in projection.revisions
        ]
        projection.rejected_segment_ids = [
            segment_id
            for segment_id in batch.segment_ids
            if segment_id not in set(projection.accepted_segment_ids).union(projection.no_revision_segment_ids)
        ]
        if projection.rejected_segment_ids and projection.revisions:
            projection.correction_state = "partially_completed"
        elif projection.rejected_segment_ids:
            projection.correction_state = "correction_rejected"
        elif projection.no_revision_segment_ids and not projection.revisions:
            projection.correction_state = "no_revision_needed"
        elif attempt.degraded:
            projection.correction_state = "degraded"
        else:
            projection.correction_state = "completed"
        completed_at_ms = int(time.time() * 1_000)
        return completed_at_ms

    def _successful_correction_commit(self, projection, correction_status, batch, completed_at_ms, attempt):
        def commit_correction_batch(latest: dict[str, Any]) -> dict[str, Any]:
            completed = realtime_transcript_correction.apply_revision_events(
                latest,
                projection.revisions,
                status={
                    **correction_status(
                        latest,
                        state=projection.correction_state,
                        rejected_segment_ids=projection.rejected_segment_ids,
                        accepted_segment_ids=[*projection.accepted_segment_ids, *projection.no_revision_segment_ids],
                        rejection_reasons=projection.rejection_reasons,
                    ),
                    "processed_segment_ids": sorted(
                        set(
                            (latest.get("realtime_transcript_correction") or {}).get("processed_segment_ids") or []
                        ).union(projection.no_revision_segment_ids)
                    ),
                },
            )
            completed = _recompute_asr_semantic_quality(completed)
            return realtime_transcript_correction.commit_batch_audit(
                completed,
                batch_id=batch.batch_id,
                status=(
                    "partially_completed"
                    if projection.correction_state == "partially_completed"
                    else "rejected"
                    if projection.correction_state == "correction_rejected"
                    else "completed"
                ),
                completed_at_ms=completed_at_ms,
                usage=attempt.usage,
                rejection_reasons=projection.rejection_reasons,
                **batch.audit_metadata,
                degraded=bool(attempt.degraded),
                fallback=True,
                retry=batch.retry_count > 0,
            )

        return commit_correction_batch

    def _save_corrected_batch_response(self, session_id, commit_correction_batch, batch, projection):
        try:
            updated = self.asr_live_repo.update(
                session_id,
                commit_correction_batch,
            )
        except KeyError:
            # Stop/cleanup may intentionally delete a session while a remote
            # correction is still in flight. The result is no longer usable.
            return {
                "session_id": session_id,
                "called": False,
                "gate": {
                    "eligible": False,
                    "reason": "session_deleted",
                    "policy_version": realtime_transcript_correction.POLICY_VERSION,
                },
                "status": {
                    "policy_version": realtime_transcript_correction.POLICY_VERSION,
                    "status": "session_deleted",
                },
                "revision_count": 0,
                "transcript_revisions": [],
                "no_revision_segment_ids": [],
            }
        return {
            "session_id": session_id,
            "called": True,
            "gate": batch.gate,
            "status": dict(updated.get("realtime_transcript_correction") or {}),
            "revision_count": len(projection.revisions),
            "transcript_revisions": projection.revisions,
            "no_revision_segment_ids": projection.no_revision_segment_ids,
        }

    def _publish_correction_outcome(self, attempt, batch, session_id):
        projection = _CorrectionProjection()
        projection.decoded = realtime_transcript_correction.decode_indexed_batch(
            attempt.corrected_batch,
            batch.final_events,
            read_only_context=attempt.read_only_context,
        )
        projection.batch_at_ms = max((int(event.get("at_ms") or 0) for event in batch.final_events), default=0)

        correction_status = self._correction_status_builder(projection, batch)

        if projection.decoded is None:
            return self._reject_correction_mapping(correction_status, batch, attempt, session_id)

        completed_at_ms = self._project_decoded_correction(projection, batch, attempt, session_id)

        commit_correction_batch = self._successful_correction_commit(
            projection,
            correction_status,
            batch,
            completed_at_ms,
            attempt,
        )

        return self._save_corrected_batch_response(session_id, commit_correction_batch, batch, projection)
