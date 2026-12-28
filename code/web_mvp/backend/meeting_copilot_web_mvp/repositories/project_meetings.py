"""Shared meeting membership for both project history and the paged workbench."""

from __future__ import annotations

import json

# Keep copied sources in the reverse index even when their origin needs review.
# A historic association by itself never grants permission to use the source.
MEMBERS = """
SELECT meeting_id FROM meeting_knowledge_context WHERE project_id=:project AND selection_mode!='none'
UNION
SELECT source_meeting_id FROM knowledge_documents
WHERE project_id=:project AND status!='deleted' AND source_meeting_id IS NOT NULL
"""

_HISTORY_PROJECTS = """
WITH visible AS (SELECT value AS id FROM json_each(:ids)),
links AS (
    SELECT c.meeting_id,c.project_id,0 AS priority,c.updated_at_ms AS linked
    FROM meeting_knowledge_context c JOIN visible v ON v.id=c.meeting_id
    WHERE c.project_id IS NOT NULL AND c.selection_mode!='none'
    UNION ALL
    SELECT d.source_meeting_id,d.project_id,1,d.created_at_ms
    FROM knowledge_documents d JOIN visible v ON v.id=d.source_meeting_id WHERE d.status!='deleted'
)
SELECT l.meeting_id,p.id,p.name FROM links l JOIN knowledge_projects p ON p.id=l.project_id
WHERE (:project IS NULL OR p.id=:project)
ORDER BY l.priority,l.linked DESC,p.id
"""

_PROJECT_MEETINGS = f"""
WITH members AS ({MEMBERS}),
visible AS (
    SELECT m.* FROM meetings m JOIN members b ON b.meeting_id=m.id
    WHERE NOT EXISTS(SELECT 1 FROM meeting_tombstones t WHERE t.meeting_id=m.id)
      AND (:before_time IS NULL OR (m.created_at_ms, m.id) < (:before_time, :before_id))
    ORDER BY m.created_at_ms DESC, m.id DESC LIMIT :size OFFSET :skip
)
SELECT m.id AS meeting_id,m.title,m.created_at_ms,m.state AS status,
    (SELECT COUNT(*) FROM transcript_segments t
        WHERE t.meeting_id=m.id AND t.duplicate_of_segment_id IS NULL) AS transcript_segment_count,
    (EXISTS(SELECT 1 FROM minutes n WHERE n.meeting_id=m.id)
     OR EXISTS(SELECT 1 FROM review_documents r WHERE r.meeting_id=m.id AND r.document_kind='minutes'
          AND (r.user_content_json IS NOT NULL OR r.ai_content_json IS NOT NULL))) AS has_minutes,
    EXISTS(SELECT 1 FROM review_documents r WHERE r.meeting_id=m.id AND r.user_modified=1
        AND r.user_content_json IS NOT NULL AND r.dirty_state='saved') AS has_user_final,
    d.id AS archived_document_id,
    COALESCE((SELECT MAX(s.created_at_ms) FROM knowledge_source_versions s
              WHERE s.document_id=d.id), d.created_at_ms) AS archived_at_ms
FROM visible m LEFT JOIN knowledge_documents d ON d.id=(
    SELECT k.id FROM knowledge_documents k WHERE k.project_id=:project AND k.source_meeting_id=m.id
    AND k.status!='deleted' ORDER BY k.updated_at_ms DESC,k.created_at_ms DESC,k.id DESC LIMIT 1
)
ORDER BY m.created_at_ms DESC,m.id DESC
"""


def restrict_history(where, parameters, project_id):
    if project_id is None:
        return where, parameters
    if not project_id.strip():
        raise ValueError("请选择有效项目。")
    prefix = " AND " if where else "WHERE "
    members = MEMBERS.replace(":project", "?")
    return where + prefix + f"m.id IN ({members})", [*parameters, project_id, project_id]


def visible_projects(connection, visible, project_id):
    if not visible:
        return {}
    params = {"project": project_id, "ids": json.dumps([row["id"] for row in visible])}
    assignments = {}
    for meeting_id, pid, name in connection.execute(_HISTORY_PROJECTS, params):
        assignments.setdefault(meeting_id, {"project_id": pid, "project_name": name})
    return assignments


def meeting_count(connection, project_id):
    query = f"""SELECT count(*) FROM meetings m JOIN ({MEMBERS}) b ON b.meeting_id=m.id
                WHERE NOT EXISTS(SELECT 1 FROM meeting_tombstones t WHERE t.meeting_id=m.id)"""
    return connection.execute(query, {"project": project_id}).fetchone()[0]


def meeting_page(connection, project_id, *, limit, offset=0, cursor=None):
    if cursor and offset:
        raise ValueError("分页不能同时使用游标和偏移量。")
    if cursor and (type(cursor["updated_at_ms"]) is not int or not isinstance(cursor["id"], str)):
        raise ValueError("分页游标无效。")
    # Reuse the knowledge API's opaque time + ID cursor, sorted by creation time.
    params = dict(project=project_id, before_time=cursor["updated_at_ms"] if cursor else None,
                  before_id=cursor["id"] if cursor else None, size=limit + 1, skip=offset)
    rows = connection.execute(_PROJECT_MEETINGS, params).fetchall()
    items = [{**row, "has_minutes": bool(row["has_minutes"]), "has_user_final": bool(row["has_user_final"])}
             for row in rows[:limit]]
    last = items[-1] if len(rows) > limit else None
    return {"items": items, "has_more": bool(last), "next_cursor":
            {"id": last["meeting_id"], "updated_at_ms": last["created_at_ms"]} if last else None}
