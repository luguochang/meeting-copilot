"""One explicit archive action, one SQLite transaction, no network in the transaction."""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException

from ..knowledge_repository import KnowledgeConflict, KnowledgeRepository, KnowledgeScopeError, _now
from ..repositories.errors import MeetingDeletedError, ReviewDocumentConflict
from ..repositories.meeting_events import MeetingEventMixin
from ..repositories.meeting_transcripts import MeetingTranscriptsMixin
from ..repositories.review_documents import ReviewDocumentsMixin
from ..review_export import review_library_content
from ..schemas.knowledge_archive import ArchiveRequest
from ..source_library_import import LibrarySourceError
from ..source_library_provenance import library_source_is_current
from . import knowledge_summary


class _ArchiveReview(ReviewDocumentsMixin, MeetingEventMixin, MeetingTranscriptsMixin):
    """Run the original user-final and event contract on the archive's existing connection.

    The standalone persistence service owns a different SQLite connection. Calling it inside
    BEGIN IMMEDIATE would either block or commit a final even if copying/indexing it failed.
    These mixins only need the library lock, connection and nested write savepoint.
    """

    def __init__(self, library: KnowledgeRepository) -> None:
        self._conn = library._conn
        self._lock = library._lock
        self._write_transaction = library._write


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


def _bind(library: KnowledgeRepository, meeting_id: str, project_id: str, now: int) -> None:
    meeting = library._conn.execute(
        "SELECT 1 FROM meetings m WHERE m.id=? AND NOT EXISTS "
        "(SELECT 1 FROM meeting_tombstones t WHERE t.meeting_id=m.id)", (meeting_id,),
    ).fetchone()
    if not meeting:
        raise _error(404, "meeting_not_found", "会议不存在或已删除。")
    try:
        project = library.get_project(project_id)
    except KeyError:
        raise _error(404, "project_not_found", "找不到目标项目，请重新选择。") from None
    if project["archived_at_ms"] is not None:
        raise _error(409, "project_archived", "项目已归档，请先恢复项目或选择其他项目。")
    current = library.get_meeting_context(meeting_id)
    # A replay in the same project must not widen an explicit folder/document selection.
    if current["project_id"] != project_id:
        library.bind_meeting_context(
            meeting_id, project_id, expected_revision=current["context_revision"], now_ms=now,
        )


def _current_final(library: KnowledgeRepository, meeting_id: str, request: ArchiveRequest, now: int) -> dict:
    reviews = _ArchiveReview(library)
    kind = request.document_kind
    try:
        document = reviews.get_review_document(meeting_id, kind)
    except KeyError:
        raise _error(409, "review_required", "尚无可归档的文稿，请先生成或保存终稿。") from None
    if document["dirty_state"] != "saved":
        raise _error(409, "source_needs_review", "文稿依据已变化，请核对并重新保存终稿后再归档。")
    # The system-initialized copy has a user_version but is not a human-approved final.
    authored = document["user_final"]["modified"]
    if not authored and not request.accept_ai_draft_as_final:
        raise _error(409, "human_final_required", "请先保存人工终稿，或明确确认采纳当前 AI 初稿。")
    source = document["user_final" if authored else "ai_generated"]
    content = source["content"]
    if source["version"] < 1 or not content or not review_library_content(kind, content).strip():
        raise _error(409, "empty_document", "所选文稿为空，请先核对并保存有效内容。")
    if authored:
        return document
    return reviews.save_user_final_document(
        meeting_id=meeting_id, document_kind=kind, expected_revision=document["revision"],
        content=content, now_ms=now,
    )


def _copy_final(ctx, final: dict, project_id: str, now: int) -> dict:
    # Read the current copy revision under the same write lock as the importer's CAS.
    binding = ctx.knowledge_repository._conn.execute(
        "SELECT d.revision FROM knowledge_source_bindings b JOIN knowledge_documents d ON d.id=b.document_id "
        "WHERE b.source_kind='review_document' AND b.source_id=? AND b.project_id=?",
        (final["document_id"], project_id),
    ).fetchone()
    return ctx.app.state.source_library_importer.import_final(
        final["meeting_id"], final["document_kind"],
        expected_source_version=final["user_final"]["version"],
        expected_document_revision=binding[0] if binding else None,
        now_ms=now,
    )


def _confirm(library: KnowledgeRepository, imported: dict, requested: bool, now: int) -> bool:
    document, version = imported["document"], imported["version"]
    did, vid = document["id"], version["id"]
    if not library_source_is_current(library._conn, did, vid):
        raise _error(409, "source_needs_review", "原文已变化，请核对终稿后再归档。")
    if document["status"] == "active" and document["active_version_id"] == vid and version["confirmed_at_ms"] is not None:
        return True
    if not requested:
        return False
    if imported["already_imported"]:
        # Allow a previous unconfirmed import to be confirmed, never roll back an
        # independently edited library version or reactivate a withdrawn confirmation.
        newer = library._conn.execute(
            "SELECT 1 FROM knowledge_versions WHERE document_id=? AND number>? LIMIT 1",
            (did, version["number"]),
        ).fetchone()
        if newer or version["confirmed_at_ms"] is not None:
            return False
    library.confirm_version(did, vid, expected_revision=document["revision"], now_ms=now)
    return True


def _reconcile(ctx, final: dict, project_id: str, replay: bool) -> str:
    library = ctx.knowledge_repository
    queue = ctx.app.state.project_reconcile_queue
    if queue is None:
        raise _error(503, "reconcile_unavailable", "项目核对服务暂不可用，请稍后重试。")
    version = final["user_final"]["version"]
    if replay:
        existing = library._conn.execute(
            "SELECT id FROM project_reconcile_jobs WHERE project_id=? AND meeting_id=? AND document_kind=? "
            "AND json_extract(source_refs_json,'$[0].source_id')=? AND json_extract(source_refs_json,'$[0].version')=? "
            "ORDER BY created_at_ms DESC,id DESC LIMIT 1",
            (project_id, final["meeting_id"], final["document_kind"], final["document_id"], version),
        ).fetchone()
        if existing:
            return existing[0]
    queue.outcomes.reconcile(project_id)
    return queue.enqueue(
        final["meeting_id"], document_kind=final["document_kind"],
        expected_project_revision=library.get_project(project_id)["revision"],
        expected_source_version=version,
    )["id"]


def _write_archive(ctx, meeting_id: str, request: ArchiveRequest) -> dict:
    library = ctx.knowledge_repository
    with library._write():
        now = _now()
        _bind(library, meeting_id, request.project_id, now)
        final = _current_final(library, meeting_id, request, now)
        imported = _copy_final(ctx, final, request.project_id, now)
        confirmed = _confirm(library, imported, request.confirm_available, now)
        version_id = imported["version"]["id"]
        summary = knowledge_summary.ensure_summary(library._conn, version_id)
        replay = imported["already_imported"]
        job_id = _reconcile(ctx, final, request.project_id, replay) if request.trigger_reconcile else None
        return {
            "project_id": request.project_id,
            "meeting_id": meeting_id,
            "document_id": imported["document"]["id"],
            "version_id": version_id,
            "user_version": final["user_final"]["version"],
            "confirmed": confirmed,
            "summary": summary,
            "reconcile_job_id": job_id,
            "already_archived": replay,
        }


def archive_to_project(ctx, meeting_id: str, payload: ArchiveRequest) -> dict[str, Any]:
    if ctx.knowledge_repository is None:
        raise _error(503, "knowledge_storage_unavailable", "归档需要启用本地 SQLite 存储。")
    try:
        result = _write_archive(ctx, meeting_id, payload)
    except LibrarySourceError as exc:
        from ..source_library_api import MESSAGES

        raise _error(409, exc.code, MESSAGES.get(exc.code, "原文暂时无法归档，请核对终稿。")) from None
    except MeetingDeletedError:
        raise _error(404, "meeting_not_found", "会议不存在或已删除。") from None
    except (KnowledgeConflict, KnowledgeScopeError, ReviewDocumentConflict, sqlite3.IntegrityError, KeyError):
        raise _error(409, "archive_conflict", "资料版本或项目范围已变化，请刷新并核对后重试。") from None
    except ValueError:
        raise _error(409, "archive_invalid", "请核对所选文稿内容、长度及项目状态后重试。") from None
    if payload.trigger_summary and result["confirmed"]:
        knowledge_summary.schedule_summary(ctx.knowledge_repository, result["version_id"])
    return result
