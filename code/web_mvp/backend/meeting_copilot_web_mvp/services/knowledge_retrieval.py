"""Read-only project retrieval on the caller's connection, including evidence revalidation."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any, Mapping

from ..knowledge_repository import KnowledgeScopeError, _tokens
from ..project_outcomes import review_content_text
from ..source_library_provenance import library_source_is_current, source_snapshot

_OVERVIEW = re.compile(
    r"进[度展]|概[况述括]|现状|动态|总结|梳理|回顾|简报|安排|下一步|上次|前次|上回|最近|之前|上周|此前|"
    r"结论|决定|决策|待办|行动项|未完成|未闭环|遗留|跟进|阻塞|到哪一步|怎么[样了]|情况如何|项目.{0,10}(?:如何|怎么样|情况|状态|到哪|风险)|"
    r"\b(?:status|progress|overview|summary|decisions?|action items?|last meeting|next steps?)\b", re.I,
)
_STATES = ("((i.type='decision' AND i.status='active') OR (i.type='task' AND i.status IN ('active','unknown'))) "
           "AND i.confirmed_at_ms IS NOT NULL AND p.archived_at_ms IS NULL")
_DOCUMENTS = (
    " FROM knowledge_documents d JOIN knowledge_versions v ON v.id=d.active_version_id AND v.document_id=d.id "
    "JOIN knowledge_projects p ON p.id=d.project_id "
)
_ACTIVE = " d.project_id=? AND d.status='active' AND v.confirmed_at_ms IS NOT NULL AND p.archived_at_ms IS NULL "
_SUMMARIES = (
    "SELECT d.id AS document_id,d.project_id,d.title,d.source_meeting_id,v.id AS version_id,v.number AS version,"
    "v.content_hash,s.summary_text,s.summary_source" + _DOCUMENTS +
    "JOIN knowledge_document_summaries s ON s.version_id=v.id AND s.document_id=d.id "
    "AND s.project_id=d.project_id AND s.content_hash=v.content_hash WHERE" + _ACTIVE
)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def meeting_scope(connection, meeting_id):
    row = connection.execute("SELECT * FROM meeting_knowledge_context WHERE meeting_id=?", (meeting_id,)).fetchone()
    if row is None or row["selection_mode"] not in {"documents", "project"} or row["project_id"] is None:
        return None
    return {**dict(row), "selected_document_ids": json.loads(row["selected_document_ids_json"])}


def _selection(context):
    """Build the same bounded SQL selection for span, summary and outcome source checks."""
    project = context["project_id"]
    clauses, params = [], [project]
    if context["selection_mode"] == "documents":
        clauses.append(" AND d.id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(context["selected_document_ids"]))
    if context["folder_id"] is not None:
        clauses.append(
            " AND d.folder_id IN (WITH RECURSIVE folders(id) AS ("
            "SELECT id FROM knowledge_folders WHERE id=? AND project_id=? "
            "UNION SELECT f.id FROM knowledge_folders f JOIN folders ON f.parent_id=folders.id WHERE f.project_id=?) "
            "SELECT id FROM folders)"
        )
        params.extend((context["folder_id"], project, project))
    return "".join(clauses), params


def span_current(connection, context, ref):
    if not context or context["project_id"] != ref.get("project_id") or ref.get("source_type") != "document":
        return False
    filters, params = _selection(context)
    row = connection.execute(
        "SELECT d.source_meeting_id,d.title,v.number,v.content_hash,s.text,s.locator_json" + _DOCUMENTS +
        "JOIN knowledge_spans s ON s.version_id=v.id WHERE" + _ACTIVE + filters +
        " AND d.id=? AND v.id=? AND s.id=?",
        (*params, ref.get("document_id"), ref.get("version_id"), ref.get("source_id")),
    ).fetchone()
    quote = ref.get("quote")
    if not row or not isinstance(quote, str) or not quote.strip() or quote not in row["text"]:
        return False
    if ref.get("retrieval_mode") is not None and (
        ref.get("retrieval_mode") != "fts5_span" or row["source_meeting_id"] != ref.get("source_meeting_id")
        or row["title"] != ref.get("title")
    ):
        return False
    return (row["number"] == ref.get("version") and row["content_hash"] == ref.get("content_hash")
            and json.loads(row["locator_json"]) == ref.get("locator")
            and library_source_is_current(connection, ref["document_id"], ref["version_id"]))


def _meeting_bound(connection, project_id, meeting_id):
    return connection.execute(
        "SELECT 1 FROM meeting_knowledge_context WHERE meeting_id=? AND project_id=? AND selection_mode!='none'",
        (meeting_id, project_id),
    ).fetchone() is not None


def _entity_current(connection, ref):
    meeting, entity, version = ref["meeting_id"], ref["source_id"], ref["version"]
    row = connection.execute(
        "SELECT kind,status,text,owner,deadline,mitigation FROM meeting_entities "
        "WHERE meeting_id=? AND entity_id=? AND version=? AND status='confirmed' AND EXISTS ("
        "SELECT 1 FROM meeting_events WHERE meeting_id=? AND aggregate_id=? AND idempotency_key IN (?,?))",
        (meeting, entity, version, meeting, entity, f"meeting.entity.status:{entity}:{version}",
         f"meeting.entity.user_edit:{entity}:{version}"),
    ).fetchone()
    if not row or _digest(dict(row)) != ref.get("content_hash"):
        return False
    text = row["text"] + (f"\n负责人：{row['owner']}" if row["owner"] else "")
    text += f"\n期限：{row['deadline']}" if row["deadline"] else ""
    return ref["quote"] in text


def _current_reference(connection, context, ref):
    if ref["project_id"] != context["project_id"] or not ref["quote"].strip():
        return False
    if ref["source_type"] == "document":
        return span_current(connection, context, ref)
    if context["folder_id"] is not None or context["selection_mode"] != "project":
        return False  # Direct meeting facts are not members of a selected document set.
    if not _meeting_bound(connection, context["project_id"], ref["meeting_id"]):
        return False
    if ref["source_type"] == "meeting_entity":
        return _entity_current(connection, ref)
    if ref["source_type"] != "review_document":
        return False
    current = source_snapshot(connection, "review_document", ref["source_id"])
    return (current["source_meeting_id"] == ref["meeting_id"] and current["source_version"] == ref["version"]
            and current["source_hash"] == ref["content_hash"] and ref.get("version_kind") == "user_final"
            and ref["quote"] in review_content_text(current["source_content"]))


def outcome_visible(connection, context, item):
    if not context or context.get("selection_mode") not in {"project", "documents"}:
        return False
    if item["project_id"] != context["project_id"] or item["confirmed_at_ms"] is None:
        return False
    if item["type"] not in {"decision", "task"}:
        return False
    if item["status"] != "active" and not (item["status"] == "unknown" and item["type"] == "task"):
        return False
    if item["source_meeting_id"] and not _meeting_bound(connection, context["project_id"], item["source_meeting_id"]):
        return False
    try:
        refs = json.loads(item["source_refs_json"])
        if not refs:
            return (item["origin"] == "user" and context["folder_id"] is None
                    and context["selection_mode"] == "project")
        return all(_current_reference(connection, context, ref) for ref in refs)
    except (KeyError, AttributeError, TypeError, ValueError):
        return False


def current_outcomes(connection: sqlite3.Connection, context: Mapping[str, Any], *, per_type=3) -> list[dict]:
    """Confirmed outcomes with still-valid references. No write-side reconciliation during a read."""
    if per_type <= 0 or not context or context.get("selection_mode") not in {"project", "documents"}:
        return []
    result = []
    for kind in ("decision", "task"):
        rows = connection.execute(
            "SELECT i.* FROM project_state_items i JOIN knowledge_projects p ON p.id=i.project_id "
            "WHERE i.project_id=? AND i.type=? AND " + _STATES + " ORDER BY i.effective_at_ms DESC,i.id DESC",
            (context["project_id"], kind),
        )
        remaining = per_type
        for item in rows:
            if outcome_visible(connection, context, item):
                result.append(dict(item))
                remaining -= 1
                if not remaining:
                    break
    return sorted(result, key=lambda item: (item["effective_at_ms"], item["id"]), reverse=True)


def _outcome_item(connection, row):
    refs = json.loads(row["source_refs_json"])
    document_id = next((r["document_id"] for r in refs if r["source_type"] == "document"), None)
    meeting = row["source_meeting_id"] or next((r["meeting_id"] for r in refs if r.get("meeting_id")), None)
    if not meeting and document_id:
        source = connection.execute("SELECT source_meeting_id FROM knowledge_documents WHERE id=?", (document_id,)).fetchone()
        meeting = source[0] if source else None
    title = "已确认决策" if row["type"] == "decision" else "未完成待办"
    if row["status"] == "unknown":
        title = "待核实进展的待办"
    quote = row["text"] + (f"\n负责人：{row['owner']}" if row["owner"] else "")
    quote += f"\n期限：{row['due']}" if row["due"] else ""
    identity = f"{row['id']}:{row['revision']}"
    return dict(source_type="project_state", retrieval_mode="project_state", source_id="state:" + identity,
                version_id=identity, version=row["revision"], title=title, document_id=document_id,
                project_id=row["project_id"], source_meeting_id=meeting, content_hash=_digest(dict(row)), quote=quote,
                locator={"type": "project_state", "item_id": row["id"], "kind": row["type"], "status": row["status"]})


def _summary_item(row):
    item = dict(row)
    text = item.pop("summary_text")
    digest = _digest([text, item["summary_source"]])
    return dict(**item, source_type="document", retrieval_mode="document_summary", quote=text,
                source_id=f"summary:{row['version_id']}:{digest}", locator={"type": "document_summary"})


def _summary_candidates(connection, context, required_terms):
    filters, params = _selection(context)
    # Narrow literal requests in SQLite before doing per-document provenance checks.
    if required_terms:
        filters += " AND instr(lower(d.title || ' ' || s.summary_text), ?) > 0"
        params.append(max(required_terms, key=len))
    rows = connection.execute(_SUMMARIES + filters + " ORDER BY v.confirmed_at_ms DESC,d.id DESC", params)
    for row in rows:
        if row["summary_text"].strip() and library_source_is_current(connection, row["document_id"], row["version_id"]):
            yield _summary_item(row)


def _read_derived(connection, context, source_id):
    """Resolve only in current scope. An older summary must not silently resolve to its replacement."""
    parts = source_id.split(":")
    if len(parts) != 3:
        return None
    item = None
    if parts[0] == "summary":
        filters, params = _selection(context)
        row = connection.execute(_SUMMARIES + filters + " AND v.id=?", (*params, parts[1])).fetchone()
        if row and library_source_is_current(connection, row["document_id"], row["version_id"]):
            item = _summary_item(row)
    elif parts[0] == "state":
        row = connection.execute(
            "SELECT i.* FROM project_state_items i JOIN knowledge_projects p ON p.id=i.project_id "
            "WHERE i.project_id=? AND i.id=? AND " + _STATES, (context["project_id"], parts[1]),
        ).fetchone()
        if row and outcome_visible(connection, context, row):
            item = _outcome_item(connection, row)
    return item if item and item["source_id"] == source_id else None


def read_derived_source(connection, source_id, *, meeting_id=None, project_id=None):
    if meeting_id is None:
        context = {"selection_mode": "project", "folder_id": None, "project_id": project_id}
    else:
        context = meeting_scope(connection, meeting_id)
    if context and context["project_id"] and project_id in {None, context["project_id"]}:
        item = _read_derived(connection, context, source_id)
        if item:
            if meeting_id is not None:
                item["context_revision"] = context["context_revision"]
            return item
    raise KnowledgeScopeError("资料来源已变化或不在当前范围内，请重新核对。")


def project_source_current(connection, context, ref):
    if not context or ref.get("context_revision") != context["context_revision"]:
        return False
    if ref.get("retrieval_mode") not in {"document_summary", "project_state"}:
        return span_current(connection, context, ref)
    source_id = ref.get("source_id")
    if not isinstance(source_id, str):
        return False
    canonical = _read_derived(connection, context, source_id)
    if not canonical or any(ref.get(k) != value for k, value in canonical.items() if k != "quote"):
        return False
    quote = ref.get("quote")
    return isinstance(quote, str) and bool(quote.strip()) and canonical["quote"].startswith(quote)


def _fallback(connection, context, question, query, hits, limit):
    # A literal query such as an unknown alias must not select unrelated material.
    # For broad questions, approved project context is itself the relevance signal.
    broad = bool(_OVERVIEW.search(question))
    tokens = set(_tokens(query, query=True))
    if not broad and not tokens:
        return []

    def relevant(item):
        return broad or tokens.issubset(_tokens(item["title"] + " " + item["quote"], query=True))

    rows = current_outcomes(connection, context, per_type=limit)
    state = [_outcome_item(connection, row) for row in rows]
    decisions = [item for item in state if item["locator"]["kind"] == "decision" and relevant(item)]
    tasks = [item for item in state if item["locator"]["kind"] == "task" and relevant(item)]
    seen = {item["document_id"] for item in hits}
    summaries = []
    for summary in _summary_candidates(connection, context, () if broad else tokens):
        if (broad or summary["document_id"] not in seen) and relevant(summary):
            summaries.append(summary)
            if len(summaries) >= limit:
                break
    # Keep space for each kind of evidence, even if a project has many open tasks.
    groups = (decisions, tasks, summaries)
    return [group[n] for n in range(limit) for group in groups if n < len(group)][:limit]


def project_evidence(repository, context, question, query, *, limit, memory_scene, include_fallback):
    """FTS5/BM25 remains primary. Sparse exact results can use additional scoped evidence."""
    if not query or context["selection_mode"] == "none":
        return []
    if context["selection_mode"] == "documents" and not context["selected_document_ids"]:
        return []
    meeting_id = context["meeting_id"]
    with repository._lock:
        hits = repository.search_for_meeting(meeting_id, query, limit=limit, memory_scene=memory_scene)
        exact_count = len(hits)
        if not hits:
            hits = repository.search_for_meeting(meeting_id, query, limit=limit, memory_scene=memory_scene,
                                                 match_mode="any")
        if not include_fallback or exact_count >= 2:
            return hits
        extra = _fallback(repository._conn, context, question, query, hits, limit)
        # Weak OR matches for generic words must not crowd out the actual project overview.
        if extra and not exact_count:
            return (hits[:1] + extra + hits[1:])[:limit]
        return (hits + extra)[:limit]
