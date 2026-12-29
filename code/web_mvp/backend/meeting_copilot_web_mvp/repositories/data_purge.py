from __future__ import annotations

import json
import time
from typing import Any, Mapping

from .projection_utils import _json_dump
from .validation import _required, _validated_deletion_scope


class DataPurgeMixin:
    def _purge_derived_data_locked(self, meeting_id: str) -> dict[str, int]:
        # A streaming job has no durable row yet. Revoke its right to publish as well.
        getattr(self, "_copilot_claims", {}).pop(meeting_id, None)
        counts: dict[str, int] = {}
        counts["review_document_revisions"] = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM review_document_revisions WHERE document_id IN ("
                "SELECT document_id FROM review_documents WHERE meeting_id = ?) ",
                (meeting_id,),
            ).fetchone()[0]
        )
        for table in (
            "suggestions",
            "minutes",
            "approach_artifacts",
            "search_documents",
            "review_documents",
            "meeting_entities",
            "jobs",
            "speaker_attributions",
            "speaker_turns",
            "speaker_runs",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        result = self._conn.execute(
            "DELETE FROM meeting_events WHERE meeting_id = ? AND ("
            "aggregate_type IN ('suggestion', 'meeting_entity', 'meeting_intelligence', "
            "'review_document') OR type LIKE 'suggestion.%' OR "
            "type LIKE 'review_document.%' OR type IN ("
            "'meeting.topic.updated', 'meeting.open_question.updated', "
            "'meeting.decision.updated', 'meeting.action_item.updated', "
            "'meeting.risk.updated', 'meeting.intelligence.applied', "
            "'meeting.review_job.retry_requested', 'meeting.minutes.ready', "
            "'meeting.approach.ready', 'meeting.index.ready', "
            "'transcript.segment.speaker_revised'))",
            (meeting_id,),
        )
        counts["derived_events"] = int(result.rowcount)
        return counts

    def _purge_recording_data_locked(self, meeting_id: str) -> dict[str, int]:
        counts: dict[str, int] = {}
        for table in (
            "transcript_recovery_jobs",
            "recording_import_jobs",
            "recording_derivations",
            "recording_exports",
            "recording_sessions",
            "audio_chunks",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        result = self._conn.execute(
            "DELETE FROM meeting_events WHERE meeting_id = ? AND type LIKE 'recording.%'",
            (meeting_id,),
        )
        counts["recording_events"] = int(result.rowcount)
        return counts

    def _purge_transcript_data_locked(self, meeting_id: str) -> dict[str, int]:
        counts = self._purge_derived_data_locked(meeting_id)
        for table in (
            "transcript_recovery_jobs",
            "semantic_paragraph_checkpoints",
            "semantic_paragraphs",
            "asr_checkpoints",
            "speaker_attributions",
            "transcript_segments",
            "meeting_speakers",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        result = self._conn.execute(
            "DELETE FROM meeting_events WHERE meeting_id = ? AND type LIKE 'transcript.%'",
            (meeting_id,),
        )
        counts["transcript_events"] = int(result.rowcount)
        return counts

    def _purge_all_meeting_data_locked(self, meeting_id: str, *, now_ms: int | None = None) -> dict[str, int]:
        counts: dict[str, int] = {}
        linked_final_ids = [row[0] for row in self._conn.execute("SELECT document_id FROM review_documents WHERE meeting_id=?", (meeting_id,)).fetchall()]
        linked_entity_ids = [row[0] for row in self._conn.execute("SELECT entity_id FROM meeting_entities WHERE meeting_id=?", (meeting_id,)).fetchall()]
        timestamp = max(0, int(now_ms)) if now_ms is not None else int(time.time() * 1000)
        from ..meeting_materials import delete_meeting_materials
        delete_meeting_materials(self._conn, meeting_id, timestamp)
        self._conn.execute("INSERT OR IGNORE INTO memory_exclusions(fingerprint,created_at_ms) "
                           "SELECT fingerprint,? FROM user_memories WHERE scope='meeting' AND scope_id=?", (timestamp, meeting_id))
        counts["user_memories"] = int(self._conn.execute("DELETE FROM user_memories WHERE scope='meeting' AND scope_id=?", (meeting_id,)).rowcount)
        counts["project_reconcile_jobs"] = int(self._conn.execute("SELECT COUNT(*) FROM project_reconcile_jobs WHERE meeting_id=?", (meeting_id,)).fetchone()[0])
        counts["review_document_revisions"] = int(
            self._conn.execute(
                "SELECT COUNT(*) FROM review_document_revisions WHERE document_id IN ("
                "SELECT document_id FROM review_documents WHERE meeting_id = ?)",
                (meeting_id,),
            ).fetchone()[0]
        )
        for table in (
            "suggestions",
            "jobs",
            "transcript_recovery_jobs",
            "recording_import_jobs",
            "meeting_entities",
            "minutes",
            "approach_artifacts",
            "search_documents",
            "review_documents",
            "recording_derivations",
            "recording_exports",
            "recording_sessions",
            "audio_chunks",
            "semantic_paragraph_checkpoints",
            "semantic_paragraphs",
            "asr_checkpoints",
            "speaker_attributions",
            "speaker_turns",
            "speaker_runs",
            "transcript_segments",
            "meeting_speakers",
            "meeting_events",
        ):
            result = self._conn.execute(
                f"DELETE FROM {table} WHERE meeting_id = ?",
                (meeting_id,),
            )
            counts[table] = int(result.rowcount)
        from ..source_library_provenance import invalidate_bound_sources

        for source_id in linked_final_ids:
            invalidate_bound_sources(self._conn, "review_document", source_id, timestamp)
        for source_id in linked_entity_ids:
            invalidate_bound_sources(self._conn, "meeting_entity", source_id, timestamp, source_meeting_id=meeting_id)
        result = self._conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))
        counts["meetings"] = int(result.rowcount)
        self._conn.execute("UPDATE project_reconcile_jobs SET result_proposal_id=NULL WHERE result_proposal_id IN "
                           "(SELECT id FROM project_change_proposals WHERE meeting_id=? AND status!='confirmed')", (meeting_id,))
        counts["project_change_proposals"] = int(self._conn.execute("DELETE FROM project_change_proposals WHERE meeting_id=? AND status!='confirmed'", (meeting_id,)).rowcount)
        return counts

    def complete_deletion_and_purge(
        self,
        *,
        job_id: str,
        now_ms: int,
        managed_path_results: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        job_id = _required(job_id, "job_id")
        now_ms = max(0, int(now_ms))
        normalized_path_results = {
            _required(path, "managed_path"): _required(status, "managed_path_status")
            for path, status in dict(managed_path_results or {}).items()
        }
        with self._write_transaction():
            row = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"deletion job not found: {job_id}")
            if row["status"] == "completed":
                return self._deletion_job_dict(row)
            meeting_id = str(row["meeting_id"])
            deletion_scope = _validated_deletion_scope(row["deletion_scope"])
            expected_managed_paths = set(json.loads(row["paths_json"]))
            unexpected_results = set(normalized_path_results) - expected_managed_paths
            if unexpected_results:
                raise ValueError(
                    f"managed_path_results contains paths outside the deletion job: {sorted(unexpected_results)}"
                )
            deleted_counts = self._purge_deletion_scope_locked(meeting_id, deletion_scope, now_ms)
            result_payload = {
                "deletion_scope": deletion_scope,
                "deleted_counts": deleted_counts,
                "managed_path_results": normalized_path_results,
            }
            self._conn.execute(
                "UPDATE deletion_jobs SET status = 'completed', error_class = NULL, "
                "result_json = ?, completed_at_ms = ?, updated_at_ms = ? WHERE id = ?",
                (_json_dump(result_payload), now_ms, now_ms, job_id),
            )
            self._append_governance_audit_locked(
                event_type="data_deletion.completed",
                meeting_id=meeting_id,
                deletion_job_id=job_id,
                deletion_scope=deletion_scope,
                requested_by=str(row["requested_by"]),
                retention_policy=row["retention_policy"],
                occurred_at_ms=now_ms,
                idempotency_key=f"data_deletion.completed:{job_id}",
                payload=result_payload,
            )
            completed = self._conn.execute(
                "SELECT * FROM deletion_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return self._deletion_job_dict(completed)

    def _purge_deletion_scope_locked(self, meeting_id: str, deletion_scope: str, now_ms: int) -> dict[str, int]:
        if deletion_scope == "recording":
            deleted_counts = self._purge_recording_data_locked(meeting_id)
        elif deletion_scope == "derived":
            deleted_counts = self._purge_derived_data_locked(meeting_id)
        elif deletion_scope == "transcript":
            deleted_counts = self._purge_transcript_data_locked(meeting_id)
        else:
            getattr(self, "_copilot_claims", {}).pop(meeting_id, None)
            deleted_counts = self._purge_all_meeting_data_locked(meeting_id, now_ms=now_ms)
        if deletion_scope != "all":
            self._conn.execute(
                "UPDATE meetings SET revision = revision + 1, updated_at_ms = ? WHERE id = ?",
                (now_ms, meeting_id),
            )
        return deleted_counts
