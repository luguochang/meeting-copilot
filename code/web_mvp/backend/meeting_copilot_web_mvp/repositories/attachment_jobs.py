"""Durable upload policy for the meeting attachment queue."""
import sqlite3
from typing import Any
import uuid

# The queue has no options column. Keep opt-in on the server-issued job ID
# through retry and recovery, without changing legacy jobs or the DB schema.
ENABLE_ON_IMPORT = "material_job_enable_"


def enqueue(connection: sqlite3.Connection, attachment_id: str, job_type: str, now_ms: int,
             *, auto_enable: bool = False) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM meeting_attachment_jobs WHERE attachment_id=? AND type=? "
                             "AND status IN ('queued','running')", (attachment_id, job_type)).fetchone()
    if row is not None:
        return dict(row)
    attachment = connection.execute("SELECT * FROM meeting_attachments WHERE id=?", (attachment_id,)).fetchone()
    if attachment is None:
        raise KeyError("attachment not found")
    job_id = (ENABLE_ON_IMPORT if auto_enable else "material_job_") + uuid.uuid4().hex
    connection.execute("INSERT INTO meeting_attachment_jobs(id,set_id,attachment_id,type,input_revision,input_sha256,"
                       "created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?,?)",
                       (job_id, attachment["set_id"], attachment_id, job_type, attachment["content_revision"],
                        attachment["original_sha256"], now_ms, now_ms))
    return dict(connection.execute("SELECT * FROM meeting_attachment_jobs WHERE id=?", (job_id,)).fetchone())
