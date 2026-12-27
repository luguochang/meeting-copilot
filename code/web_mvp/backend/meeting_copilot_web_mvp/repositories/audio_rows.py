from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable


class AudioRowsMixin:
    @staticmethod
    def _recording_session_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "meeting_id": row["meeting_id"],
            "track": row["track"],
            "track_id": row["track"],
            "source": row["track"],
            "epoch": int(row["epoch"]),
            "source_type": row["source_type"],
            "capture_generation": int(row["capture_generation"]),
            "status": row["status"],
            "sample_rate_hz": int(row["sample_rate_hz"]),
            "chunk_count": int(row["chunk_count"]),
            "sample_count": int(row["sample_count"]),
            "duration_ms": int(row["duration_ms"]),
            "file_size_bytes": int(row["file_size_bytes"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "output_relative_path": row["output_relative_path"],
            "journal_sha256": row["journal_sha256"],
            "output_sha256": row["output_sha256"],
            "output_file_size_bytes": row["output_file_size_bytes"],
            "error_class": row["error_class"],
            "started_at_ms": int(row["started_at_ms"]),
            "sealed_at_ms": row["sealed_at_ms"],
            "completed_at_ms": row["completed_at_ms"],
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _import_job_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "status": row["status"],
            "stage": row["stage"],
            "progress": int(row["progress"]),
            "source_relative_path": row["source_relative_path"],
            "original_filename": row["original_filename"],
            "file_size_bytes": int(row["file_size_bytes"]),
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "next_attempt_at_ms": int(row["next_attempt_at_ms"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "error_class": row["error_class"],
            "error_message": row["error_message"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _recording_export_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "track": row["track"],
            "track_id": row["track"],
            "epoch": int(row["epoch"]),
            "status": row["status"],
            "output_relative_path": row["output_relative_path"],
            "input_chunk_count": int(row["input_chunk_count"]),
            "input_sample_count": int(row["input_sample_count"]),
            "input_journal_sha256": row["input_journal_sha256"],
            "attempts": int(row["attempts"]),
            "max_attempts": int(row["max_attempts"]),
            "lease_owner": row["lease_owner"],
            "lease_until_ms": row["lease_until_ms"],
            "next_attempt_at_ms": int(row["next_attempt_at_ms"]),
            "output": json.loads(row["output_json"]) if row["output_json"] is not None else None,
            "error_class": row["error_class"],
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _recording_derivation_dict(row: sqlite3.Row) -> dict[str, Any]:
        meeting_id = str(row["meeting_id"])
        asset_id = str(row["asset_id"])
        return {
            "asset_id": asset_id,
            "meeting_id": meeting_id,
            "kind": row["kind"],
            "derivation": row["derivation"],
            "status": row["status"],
            "source_fingerprint": row["source_fingerprint"],
            "sources": json.loads(row["sources_json"]),
            "output_relative_path": row["output_relative_path"],
            "output_sha256": row["output_sha256"],
            "sample_rate_hz": row["sample_rate_hz"],
            "duration_ms": row["duration_ms"],
            "file_size_bytes": row["file_size_bytes"],
            "timeline_start_ms": row["timeline_start_ms"],
            "error_class": row["error_class"],
            "playback_url": (
                f"/v2/meetings/{meeting_id}/audio/mixed/{asset_id}/content" if row["status"] == "ready" else None
            ),
            "retention_policy": "local_until_user_deletes",
            "remote_upload_used": False,
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
        }

    @staticmethod
    def _data_governance_audit_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "event_type": row["event_type"],
            "meeting_id": row["meeting_id"],
            "deletion_job_id": row["deletion_job_id"],
            "deletion_scope": row["deletion_scope"],
            "requested_by": row["requested_by"],
            "retention_policy": row["retention_policy"],
            "occurred_at_ms": int(row["occurred_at_ms"]),
            "idempotency_key": row["idempotency_key"],
            "payload": json.loads(row["payload_json"]),
        }

    @staticmethod
    def _retention_run_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "retention_policy": row["retention_policy"],
            "status": row["status"],
            "cutoff_at_ms": int(row["cutoff_at_ms"]),
            "candidate_count": int(row["candidate_count"]),
            "deletion_job_count": int(row["deletion_job_count"]),
            "error_count": int(row["error_count"]),
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _deletion_job_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "meeting_id": row["meeting_id"],
            "deletion_scope": row["deletion_scope"],
            "requested_by": row["requested_by"],
            "retention_policy": row["retention_policy"],
            "idempotency_key": row["idempotency_key"],
            "status": row["status"],
            "managed_paths": json.loads(row["paths_json"]),
            "attempts": int(row["attempts"]),
            "error_class": row["error_class"],
            "result": json.loads(row["result_json"]) if row["result_json"] is not None else None,
            "created_at_ms": int(row["created_at_ms"]),
            "updated_at_ms": int(row["updated_at_ms"]),
            "completed_at_ms": row["completed_at_ms"],
        }

    @staticmethod
    def _normalize_audio_chunk_source_range(
        *,
        source_sequence_start: object,
        source_sequence_end: object,
        source_timestamp_start_ms: object,
        source_timestamp_end_ms: object,
    ) -> dict[str, int | None]:
        values = {
            "source_sequence_start": source_sequence_start,
            "source_sequence_end": source_sequence_end,
            "source_timestamp_start_ms": source_timestamp_start_ms,
            "source_timestamp_end_ms": source_timestamp_end_ms,
        }
        present = {name for name, value in values.items() if value is not None}
        if not present:
            return dict.fromkeys(values)
        if len(present) != len(values):
            raise ValueError(
                "native PCM source range requires sequence and timestamp start/end values"
            )
        try:
            normalized = {name: int(value) for name, value in values.items()}
        except (TypeError, ValueError) as exc:
            raise ValueError("native PCM source range values must be integers") from exc
        if any(value < 0 for value in normalized.values()):
            raise ValueError("native PCM source range values must be non-negative")
        if normalized["source_sequence_start"] > normalized["source_sequence_end"]:
            raise ValueError("native PCM source sequence range is reversed")
        if normalized["source_timestamp_start_ms"] > normalized["source_timestamp_end_ms"]:
            raise ValueError("native PCM source timestamp range is reversed")
        return normalized


def audio_chunk_from_row(
    row: sqlite3.Row, normalize_range: Callable[..., dict[str, int | None]],
) -> dict[str, Any]:
    source_range = normalize_range(
        source_sequence_start=row["source_sequence_start"],
        source_sequence_end=row["source_sequence_end"],
        source_timestamp_start_ms=row["source_timestamp_start_ms"],
        source_timestamp_end_ms=row["source_timestamp_end_ms"],
    )
    return {
        "meeting_id": row["meeting_id"],
        "track": row["track"],
        "track_id": row["track"],
        "epoch": int(row["epoch"]),
        "chunk_seq": int(row["chunk_seq"]),
        "sequence": int(row["chunk_seq"]),
        "timestamp_ms": int(row["captured_at_ms"] or row["created_at_ms"]),
        "relative_path": row["relative_path"],
        "sha256": row["sha256"],
        "sample_rate_hz": int(row["sample_rate_hz"]),
        "sample_count": int(row["sample_count"]),
        "duration_ms": int(row["duration_ms"]),
        "file_size_bytes": int(row["file_size_bytes"]),
        "status": row["status"],
        "created_at_ms": int(row["created_at_ms"]),
        **source_range,
    }
