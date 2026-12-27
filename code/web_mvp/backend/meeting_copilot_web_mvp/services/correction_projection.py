from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp import realtime_transcript_correction
from meeting_copilot_web_mvp.v2_persistence import V2Persistence, transcript_evidence_hash

from .correction_audit import V2TranscriptRevisionConflict


def _commit_v2_transcript_revisions(
    persistence: V2Persistence,
    *,
    meeting_id: str,
    causation_job_id: str,
    revisions: list[dict[str, Any]],
    max_input_transcript_seq: int,
    now_ms: int,
) -> dict[str, Any]:
    """Idempotently project validated legacy revisions into canonical V2 facts."""

    unique = _unique_revisions(revisions)
    event_count = 0
    segment_ids: list[str] = []
    for revision_id, revision in unique.items():
        payload = dict(revision.get("payload") or {})
        if str(revision.get("event_type") or "") != "transcript_revision":
            continue
        correction = dict(payload.get("correction") or {})
        if correction.get("policy_version") != realtime_transcript_correction.POLICY_VERSION:
            continue
        segment_id = str(payload.get("supersedes_segment_id") or payload.get("revision_of") or "").strip()
        original_text = str(payload.get("original_text") or "").strip()
        corrected_text = str(payload.get("normalized_text") or payload.get("text") or "").strip()
        if not segment_id or not original_text or not corrected_text:
            raise V2TranscriptRevisionConflict(f"validated correction is missing target identity: {revision_id}")

        try:
            before = persistence.get_transcript_segment(meeting_id, segment_id)
        except KeyError as exc:
            raise RuntimeError(f"correction target is not committed yet: {segment_id}") from exc
        if int(before["transcript_seq"]) > int(max_input_transcript_seq):
            continue

        committed = persistence.commit_transcript_revision(
            meeting_id=meeting_id,
            segment_id=segment_id,
            expected_evidence_hash=transcript_evidence_hash(
                segment_id,
                original_text,
            ),
            corrected_text=corrected_text,
            revision_id=revision_id,
            now_ms=now_ms,
            correlation_id=meeting_id,
            causation_id=causation_job_id,
            evidence_remap_reason="validated_meaning_preserved_correction",
        )
        if committed is None:
            raise V2TranscriptRevisionConflict(f"correction evidence changed before commit: {segment_id}")
        segment_ids.append(segment_id)
        if int(committed["revision"]) > int(before["revision"]):
            event_count += 1

    return {
        "revision_count": len(segment_ids),
        "event_count": event_count,
        "segment_ids": segment_ids,
    }


def _unique_revisions(revisions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for revision in revisions:
        revision_id = str(revision.get("id") or "").strip()
        if revision_id:
            unique[revision_id] = dict(revision)
    return unique
