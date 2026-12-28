"""Effective input for post-meeting jobs and their read-only document projections."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from ..review_export import content_items
from .projection_utils import _json_dump


def authored_transcript(conn, meeting_id: str):
    # Indexing can increment the document revision without changing the user
    # text. Bind to the revision that actually wrote the current user version.
    return conn.execute(
        "SELECT d.user_content_json, r.revision, r.created_at_ms FROM review_documents d "
        "JOIN review_document_revisions r ON r.document_id=d.document_id "
        "AND r.version_kind='user_final' AND r.version=d.user_version "
        "WHERE d.meeting_id=? AND d.document_kind='transcript' AND d.user_modified=1",
        (meeting_id,),
    ).fetchone()


def user_final_content(row):
    """Keep the original history intact while projecting an edited segment.

    Older API clients can echo a stale ASR normalization alongside edited text.
    Exports prefer normalized_text, so project the same final text into both.
    """
    content = json.loads(row["user_content_json"]) if row["user_content_json"] is not None else None
    if row["document_kind"] == "transcript" and row["user_modified"]:
        for item in content_items(content, "transcript") or []:
            if isinstance(item, dict) and "normalized_text" in item and isinstance(item.get("text"), str):
                item["normalized_text"] = item["text"]
    return content


def manual_segments(content):
    """Read the same authored list as exports. Never feed a stale normalized copy."""
    items = content_items(content, "transcript")
    if items is None:
        items = [content]
    segments = []
    for index, item in enumerate(items):
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, Mapping):
            continue
        value = item.get("text", item.get("normalized_text", ""))
        text = value.strip() if isinstance(value, str) else ""
        if text:
            segments.append({"segment_id": f"authored-{index}", "text": text})
    return segments


def review_source(conn, meeting_id, material, latest):
    signature = material
    revision = sum(item["revision"] for item in material)
    segments = material
    user = authored_transcript(conn, meeting_id)
    if user is not None:
        revision = int(user["revision"])
        segments = manual_segments(json.loads(user["user_content_json"]))
        signature = {"authored_revision": revision, "segments": segments, "recognized": material}
    return {
        "revision": revision,
        "hash": hashlib.sha256(_json_dump(signature).encode("utf-8")).hexdigest(),
        "latest": latest,
        "segments": segments,
        "authored": user is not None,
    }


def current_review_facts(documents: dict[str, Any]) -> dict[str, Any]:
    """Prefer saved review facts after a manual transcript has been regenerated.

    Keep the live discussion projection intact in storage. A user's explicit
    fact edits, including deletions, always outrank the generated document.
    """
    transcript = documents.get("transcript") or {}
    if not (transcript.get("user_final") or {}).get("modified"):
        return {}
    result = {}
    for kind, key in (("action_items", "action_items"), ("decisions", "decision_candidates"), ("risks", "risks")):
        doc = documents.get(kind) or {}
        user = doc.get("user_final") or {}
        if not user.get("modified") and doc.get("dirty_state") != "saved":
            continue
        effective = user if user.get("modified") else doc.get("ai_generated") or {}
        values = content_items(effective.get("content"), kind)
        if values is not None:
            result[key] = values
    return result
