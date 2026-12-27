"""Atomically accept an uploaded source, its meeting and its retry receipt."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from .projection_utils import _stable_id
from .validation import _validated_title


@dataclass(frozen=True)
class Upload:
    meeting_id: str
    title: str
    explicit_title: bool
    filename: str
    audio: dict[str, Any]
    deferred: bool
    now: int

    def fingerprint(self):
        identity = [self.filename, self.title, self.explicit_title, self.deferred,
                    self.audio["file_size_bytes"], self.audio["sha256"]]
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


class ReceiptConflict(ValueError):
    pass


def accept_import(store, key: str, upload: Upload):
    """Serialize contenders even when two HTTP workers share the database."""
    identity = "api.import:" + hashlib.sha256(key.encode()).hexdigest()
    fingerprint = upload.fingerprint()
    with store._write_transaction():
        event = store._conn.execute(
            "SELECT meeting_id, payload_json FROM meeting_events "
            "WHERE type='recording.import.accepted' AND idempotency_key=? LIMIT 1", (identity,)
        ).fetchone()
        if event:
            data = json.loads(event["payload_json"])
            if data["fingerprint"] != fingerprint:
                raise ReceiptConflict("这次导入的文件或选项已变化，请重新选择文件。")
            store._require_import_meeting_locked(event["meeting_id"])
            job = store.get_import_job(data["job_id"])
            return data["meeting"], job, data["source_audio"], True
        meeting, job = _insert_import(store, upload)
        store._append_event_locked(
            meeting_id=upload.meeting_id, event_type="recording.import.accepted", aggregate_type="meeting",
            aggregate_id=upload.meeting_id, occurred_at_ms=upload.now, idempotency_key=identity,
            payload={"fingerprint": fingerprint, "meeting": meeting, "source_audio": upload.audio, "job_id": job["id"]},
            correlation_id=upload.meeting_id,
        )
        return meeting, job, upload.audio, False


def _insert_import(store, upload):
    mid = upload.meeting_id
    store._raise_if_tombstoned_locked(mid)
    meeting = store._insert_meeting_locked(
        mid, upload.now, _validated_title(upload.title), "user" if upload.explicit_title else "import"
    )
    row = store._insert_import_job_locked(
        job_id=_stable_id("recording_import", mid), meeting_id=mid,
        source_relative_path=upload.audio["relative_path"], original_filename=upload.filename,
        file_size_bytes=upload.audio["file_size_bytes"], max_attempts=3, now_ms=upload.now,
        defer_transcription=upload.deferred,
    )
    return meeting, store._import_job_dict(row)
