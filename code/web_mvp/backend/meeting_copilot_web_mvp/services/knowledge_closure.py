"""Read-only project history and pre-meeting briefing on a single SQLite snapshot."""
from __future__ import annotations

from contextlib import contextmanager
import json

from ..repositories.project_meetings import meeting_count, meeting_page
from ..source_library_provenance import library_source_status
from .knowledge_retrieval import current_outcomes
from .knowledge_tasks import add_task_counts, open_tasks, outcome_card, project_scope


@contextmanager
def _project_read(library, project_id):
    # A read transaction keeps counts, source checks and summaries on one revision
    # even if a different SQLite connection saves a user final during this request.
    with library._lock:
        connection = library._conn
        connection.execute("SAVEPOINT project_brief_read")
        try:
            project = library._project(project_id)
            yield connection, {key: project[key] for key in ("id", "name", "description")}
        finally:
            connection.execute("RELEASE project_brief_read")


def project_meetings(library, project_id, *, limit, cursor=None, offset=0):
    with _project_read(library, project_id) as (connection, _):
        page = meeting_page(connection, project_id, limit=limit, cursor=cursor, offset=offset)
        return add_task_counts(connection, project_id, page)


def _documents(connection, project_id):
    # Read bounded metadata, never load the entire library's version bodies.
    return connection.execute("""
        SELECT d.id,d.title,d.status,d.source_meeting_id,d.active_version_id,b.source_kind,
               v.number AS version,v.confirmed_at_ms,s.key_terms_json,s.summary_text,s.summary_source
        FROM knowledge_documents d
        LEFT JOIN knowledge_versions v ON v.id=d.active_version_id AND v.document_id=d.id
        LEFT JOIN knowledge_document_summaries s ON s.version_id=v.id AND s.content_hash=v.content_hash
             AND s.project_id=d.project_id AND s.document_id=d.id
        LEFT JOIN knowledge_source_bindings b ON b.document_id=d.id AND b.project_id=d.project_id
        WHERE d.project_id=? AND d.status!='deleted'
        ORDER BY v.confirmed_at_ms DESC,d.updated_at_ms DESC,d.id DESC
    """, (project_id,))


def _document_cards(connection, project_id, latest, limit=8):
    cards, count, review = [], 0, 0
    for doc in _documents(connection, project_id):
        count += 1
        if not doc["active_version_id"]:
            continue
        if doc["source_kind"]:
            state = library_source_status(connection, doc["id"], doc["active_version_id"])
            if state != "current":
                review += 1
                continue
        if doc["status"] != "active" or doc["confirmed_at_ms"] is None or doc["summary_text"] is None:
            continue
        if latest and latest["meeting_id"] == doc["source_meeting_id"] and not latest["summary_text"]:
            latest["summary_text"] = doc["summary_text"]
        if len(cards) < limit:
            cards.append(dict(id=doc["id"], document_id=doc["id"], title=doc["title"],
                              version=doc["version"], version_id=doc["active_version_id"],
                              confirmed_at_ms=doc["confirmed_at_ms"], source_status="current",
                              source_meeting_id=doc["source_meeting_id"], summary_text=doc["summary_text"],
                              key_terms=json.loads(doc["key_terms_json"]), summary_source=doc["summary_source"]))
    return {"key_documents": cards, "document_count": count, "needs_review_count": review}


def briefing(library, project_id, *, exclude_meeting_id=None):
    with _project_read(library, project_id) as (connection, project):
        page = meeting_page(connection, project_id, limit=2 if exclude_meeting_id else 1)
        latest = next(({**row, "summary_text": None} for row in page["items"]
                       if row["meeting_id"] != exclude_meeting_id), None)
        documents = _document_cards(connection, project_id, latest)
        outcomes = current_outcomes(connection, project_scope(project_id), per_type=8)
        return {
            "project": project,
            "latest_meeting": latest,
            "meeting_count": meeting_count(connection, project_id),
            "confirmed_decisions": [outcome_card(item) for item in outcomes if item["type"] == "decision"],
            "open_action_items": open_tasks(connection, project_id, limit=12),
            **documents,
        }
