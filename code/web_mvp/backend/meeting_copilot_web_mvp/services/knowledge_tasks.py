"""Read-only task projections. A confirmed archive is not a project-state mutation."""
from __future__ import annotations

from collections import Counter
import json

from ..review_export import content_items
from ..source_library_provenance import library_source_is_current
from .knowledge_retrieval import outcome_visible


def project_scope(project_id):
    return dict(project_id=project_id, selection_mode="project", selected_document_ids=[], folder_id=None)


def outcome_card(row):
    card = {key: row[key] for key in ("id", "text", "owner", "due", "source_meeting_id",
                                        "status", "revision", "confirmed_at_ms")}
    return {**card, "deadline": card["due"], "source_type": "project_state"}


def _archive_items(content, kind):
    if kind == "minutes":
        if not isinstance(content, dict):
            return []
        structured = content.get("structured")
        if isinstance(structured, dict):
            content = structured
        if not isinstance(content.get("action_items"), list):
            return []
    return content_items(content, "action_items") or []


def _task_fields(value):
    item = {"text": value} if isinstance(value, str) else value
    if not isinstance(item, dict):
        return None
    text = item.get("text") or item.get("item") or item.get("task")
    if not isinstance(text, str) or not text.strip():
        return None
    if item.get("done") or item.get("completed") or item.get("status", "open") not in (
        "open", "active", "pending", "confirmed", "in_progress", "todo", "未完成", "进行中",
    ):
        return None
    due = item.get("deadline") or item.get("due") or item.get("due_date")
    owner = item.get("owner")
    return {"text": text.strip(), "owner": owner if isinstance(owner, str) else None,
            "deadline": due if isinstance(due, str) else None, "status": "open"}


def _finals(connection, project_id, ids):
    # A saved task list (including an explicit empty list) outranks older minutes.
    query = """
        SELECT d.id,d.source_meeting_id,d.active_version_id,r.document_kind,r.user_content_json,v.confirmed_at_ms
        FROM knowledge_documents d JOIN knowledge_versions v ON v.id=d.active_version_id AND v.document_id=d.id
        JOIN knowledge_source_versions s ON s.library_version_id=v.id AND s.document_id=d.id
        JOIN review_documents r ON r.document_id=s.source_id AND r.meeting_id=d.source_meeting_id
        WHERE d.project_id=? AND d.status='active' AND s.source_kind='review_document'
          AND v.confirmed_at_ms IS NOT NULL AND v.origin='meeting_user_final'
          AND r.document_kind IN ('minutes','action_items')
          AND (? IS NULL OR d.source_meeting_id IN (SELECT value FROM json_each(?)))
          AND (r.document_kind='action_items' OR NOT EXISTS (
            SELECT 1 FROM review_documents t WHERE t.meeting_id=r.meeting_id
            AND t.document_kind='action_items' AND t.user_modified=1))
        ORDER BY v.confirmed_at_ms DESC,d.id DESC
    """
    for row in connection.execute(query, (project_id, ids, ids)):
        if library_source_is_current(connection, row["id"], row["active_version_id"]):
            yield row


def _archive_tasks(connection, project_id, ids, seen):
    for doc in _finals(connection, project_id, ids):
        mid = doc["source_meeting_id"]
        items = _archive_items(json.loads(doc["user_content_json"]), doc["document_kind"])
        for ordinal, item in enumerate(items):
            fields = _task_fields(item)
            if not fields or (mid, fields["text"]) in seen:
                continue
            seen.add((mid, fields["text"]))
            yield {**fields, "id": f'{doc["active_version_id"]}:{ordinal}', "due": fields["deadline"],
                   "source_meeting_id": mid, "source_type": "review_document", "document_id": doc["id"],
                   "version_id": doc["active_version_id"], "confirmed_at_ms": doc["confirmed_at_ms"]}


def open_tasks(connection, project_id, *, meeting_ids=None, limit=None):
    """Terminal or invalidated project tasks must never resurface from archived minutes."""
    ids = json.dumps(meeting_ids) if meeting_ids is not None else None
    rows = connection.execute(
        "SELECT * FROM project_state_items WHERE project_id=? AND type='task' "
        "AND (? IS NULL OR source_meeting_id IN (SELECT value FROM json_each(?))) "
        "ORDER BY effective_at_ms DESC,id DESC", (project_id, ids, ids),
    )
    seen, items = set(), []
    scope = project_scope(project_id)
    for row in rows:
        seen.add((row["source_meeting_id"], row["text"].strip()))
        if outcome_visible(connection, scope, row):
            items.append(outcome_card(row))
            if limit and len(items) == limit:
                return items
    for task in _archive_tasks(connection, project_id, ids, seen):
        items.append(task)
        if limit and len(items) == limit:
            break
    return items


def add_task_counts(connection, project_id, page):
    ids = [item["meeting_id"] for item in page["items"]]
    if ids:
        tasks = open_tasks(connection, project_id, meeting_ids=ids)
        counts = Counter(row["source_meeting_id"] for row in tasks)
        for item in page["items"]:
            item["open_action_count"] = counts[item["meeting_id"]]
    return page
