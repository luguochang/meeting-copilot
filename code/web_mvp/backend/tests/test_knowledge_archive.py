"""Atomic archive writes and exact replay, using the real local SQLite contracts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository
from meeting_copilot_web_mvp.project_outcomes import ProjectOutcomes
from meeting_copilot_web_mvp.project_reconcile_jobs import ProjectReconcileQueue
from meeting_copilot_web_mvp.schemas.knowledge_archive import ArchiveRequest
from meeting_copilot_web_mvp.services.knowledge_archive import archive_to_project
from meeting_copilot_web_mvp.source_library_import import SourceLibraryImporter
from meeting_copilot_web_mvp.v2_persistence import V2Persistence


def context(library):
    state = SimpleNamespace(source_library_importer=SourceLibraryImporter(library),
                            project_reconcile_queue=ProjectReconcileQueue(library, ProjectOutcomes(library)))
    return SimpleNamespace(knowledge_repository=library, app=SimpleNamespace(state=state))


@pytest.fixture
def archive(tmp_path):
    storage = V2Persistence(tmp_path / "archive.sqlite")
    with storage._write_transaction():
        storage._conn.execute("INSERT INTO meetings(id,state,created_at_ms,updated_at_ms) VALUES('one','ended',100,100)")
    library = KnowledgeRepository(storage.database_path)
    project_id = library.create_project("本地归档")["id"]
    try:
        yield storage, library, context(library), project_id
    finally:
        library.close()
        storage.close()


def draft(storage, content=None, *, kind="minutes", author="initial"):
    return storage.save_ai_generated_document(
        meeting_id="one", document_kind=kind, author=author,
        content={"markdown": "初稿将在周四上线"} if content is None else content, now_ms=200,
    )


def finalize(storage, revision, text):
    return storage.save_user_final_document(
        meeting_id="one", document_kind="minutes", expected_revision=revision, content={"markdown": text}, now_ms=300,
    )


def test_approval_promotes_latest_draft_once_across_two_connections(archive):
    storage, library, ctx, project_id = archive
    draft(storage)
    current = draft(storage, {"markdown": "最新初稿周五上线"}, author="regenerate")
    assert current["user_final"]["modified"] is False
    other = KnowledgeRepository(library.database_path)
    try:
        req = ArchiveRequest(project_id=project_id)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda c: archive_to_project(c, "one", req), [ctx, context(other)]))
    finally:
        other.close()
    assert sorted(r["already_archived"] for r in results) == [False, True]
    assert results[0]["version_id"] == results[1]["version_id"]
    assert len(library.list_documents(project_id)["items"]) == 1
    assert library.get_version(results[0]["document_id"])["content"] == "最新初稿周五上线"
    revisions = storage.list_review_document_revisions("one", "minutes")
    assert len(revisions) == 4
    assert revisions[0]["version"] == current["user_final"]["version"] + 1
    assert revisions[0]["author"] == "user" and revisions[0]["version_kind"] == "user_final"
    assert storage._conn.execute("SELECT count(*) FROM meeting_events WHERE type='review_document.user_final.saved'").fetchone()[0] == 1


def test_current_human_final_wins_and_revisions_reuse_the_same_document(archive):
    storage, library, ctx, project_id = archive
    finalize(storage, 0, "周五上线")
    newest = draft(storage, {"markdown": "不能覆盖的AI稿"})
    req = ArchiveRequest(project_id=project_id, accept_ai_draft_as_final=False)
    first = archive_to_project(ctx, "one", req)
    assert first["user_version"] == 1
    assert library.get_version(first["document_id"])["content"] == "周五上线"
    finalize(storage, newest["revision"], "周六上线")
    assert library.get_document(first["document_id"])["source_status"] == "needs_review"
    updated = archive_to_project(ctx, "one", req)
    assert updated["user_version"] == 2 and not updated["already_archived"]
    assert updated["document_id"] == first["document_id"] and updated["version_id"] != first["version_id"]
    assert library.get_version(first["document_id"])["content"] == "周六上线"
    assert library.get_version(first["document_id"], first["version_id"])["source_status"] == "needs_review"


def test_replay_never_rolls_back_independent_library_edit(archive):
    storage, library, ctx, project_id = archive
    finalize(storage, 0, "会议确认稿")
    req = ArchiveRequest(project_id=project_id)
    original = archive_to_project(ctx, "one", req)
    did = original["document_id"]
    manual = library.add_version(did, "资料库另有人工修订")
    library.confirm_version(did, manual["id"], expected_revision=library.get_document(did)["revision"])
    repeated = archive_to_project(ctx, "one", req)
    assert repeated["already_archived"] and repeated["version_id"] == original["version_id"]
    assert not repeated["confirmed"]
    assert library.get_document(did)["active_version_id"] == manual["id"]


@pytest.mark.parametrize("kind,body", [
    ("decisions", {"decisions": [{"text": "青松改为按月发布"}]}),
    ("risks", {"risks": [{"text": "青松排期待确认"}]}),
    ("action_items", {"action_items": [{"text": "青松回归测试", "owner": "李华"}]}),
    ("transcript", {"segments": [{"text": "青松转写原文"}]}),
])
def test_document_kinds_and_delayed_confirmation(archive, kind, body):
    storage, library, ctx, project_id = archive
    draft(storage, body, kind=kind)
    first = archive_to_project(ctx, "one", ArchiveRequest(
        project_id=project_id, document_kind=kind, confirm_available=False,
    ))
    assert not first["confirmed"] and first["summary"]["summary_text"]
    assert not library.search("青松", project_id=project_id)
    second = archive_to_project(ctx, "one", ArchiveRequest(project_id=project_id, document_kind=kind))
    assert second["already_archived"] and second["confirmed"] and second["version_id"] == first["version_id"]
    assert library.search("青松", project_id=project_id)
    assert storage._conn.execute("SELECT count(*) FROM transcript_segments").fetchone()[0] == 0


def test_opt_in_reconciliation_and_no_ai_request_when_disabled(archive, monkeypatch):
    from meeting_copilot_web_mvp.services import knowledge_summary

    storage, library, ctx, project_id = archive
    draft(storage)
    calls = []
    monkeypatch.setattr(knowledge_summary, "schedule_summary", lambda _, vid: calls.append(vid))
    req = ArchiveRequest(project_id=project_id, trigger_summary=False, trigger_reconcile=True)
    first, second = [archive_to_project(ctx, "one", req) for _ in range(2)]
    assert first["reconcile_job_id"] and first["reconcile_job_id"] == second["reconcile_job_id"]
    assert library._conn.execute("SELECT COUNT(*) FROM project_reconcile_jobs").fetchone()[0] == 1
    assert calls == [] and first["summary"]["summary_source"] == "extractive"
    assert ctx.app.state.project_reconcile_queue.claim()["id"] == first["reconcile_job_id"]


def test_confirm_failure_rolls_back_draft_binding_revisions_and_fts(archive, monkeypatch):
    storage, library, ctx, project_id = archive
    original = draft(storage)
    old = library.create_project("源项目")
    library.bind_meeting_context("one", old["id"], document_ids=[])
    binding = library.get_meeting_context("one")
    confirm = library.confirm_version

    def fail_after_confirm(*args, **kwargs):
        confirm(*args, **kwargs)
        raise RuntimeError("archive transaction interrupted")

    monkeypatch.setattr(library, "confirm_version", fail_after_confirm)
    with pytest.raises(RuntimeError):
        archive_to_project(ctx, "one", ArchiveRequest(project_id=project_id))
    assert storage.get_review_document("one", "minutes") == original
    assert library.get_meeting_context("one") == binding
    for table in ("knowledge_documents", "knowledge_versions", "knowledge_spans", "knowledge_search",
                  "knowledge_source_bindings", "knowledge_document_summaries"):
        assert library._conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("case,status", [
    ("unknown_meeting", 404), ("unknown_project", 404), ("archived", 409), ("no_document", 409),
    ("stale", 409), ("refused", 409), ("blank", 409),
])
def test_rejections_leave_no_side_effects(archive, case, status):
    storage, library, ctx, project_id = archive
    if case != "no_document":
        draft(storage, {"markdown": " "} if case == "blank" else None)
    if case == "stale":
        with storage._write_transaction():
            storage._conn.execute("UPDATE review_documents SET dirty_state='stale'")
    if case == "archived":
        library.update_project(project_id, archived=True)
    req = ArchiveRequest(project_id="other" if case == "unknown_project" else project_id,
                         accept_ai_draft_as_final=case != "refused")
    with pytest.raises(HTTPException) as error:
        archive_to_project(ctx, "unknown" if case == "unknown_meeting" else "one", req)
    assert error.value.status_code == status
    assert any("\u4e00" <= char <= "\u9fff" for char in str(error.value.detail))
    assert library.get_meeting_context("one")["project_id"] is None
    assert library._conn.execute("SELECT COUNT(*) FROM knowledge_documents").fetchone()[0] == 0
    assert library._conn.execute("SELECT COUNT(*) FROM review_documents WHERE user_modified=1").fetchone()[0] == 0


def test_approval_flags_reject_string_coercion():
    with pytest.raises(ValidationError):
        ArchiveRequest(project_id="project", accept_ai_draft_as_final="yes")

def test_summary_only_scheduled_after_confirmed_commit(archive):
    storage, library, ctx, project_id = archive
    draft(storage)
    submitted = []

    def observe(version_id):
        assert not library._conn.in_transaction
        visible = storage._conn.execute(
            "SELECT s.version_id FROM knowledge_document_summaries s "
            "JOIN knowledge_documents d ON d.active_version_id=s.version_id WHERE s.version_id=?",
            (version_id,),
        ).fetchone()
        submitted.append(visible[0])

    library.summary_queue = SimpleNamespace(submit=observe, close=lambda: None)
    archive_to_project(ctx, "one", ArchiveRequest(project_id=project_id, confirm_available=False))
    assert not submitted
    confirmed = archive_to_project(ctx, "one", ArchiveRequest(project_id=project_id))
    assert submitted == [confirmed["version_id"]]


def test_archiving_respects_same_project_scope_and_can_rebind(archive):
    storage, library, ctx, project_id = archive
    draft(storage)
    folder = library.create_folder(project_id, "仅供归档")
    library.bind_meeting_context("one", project_id, folder_id=folder["id"], document_ids=[])
    first = archive_to_project(ctx, "one", ArchiveRequest(project_id=project_id))
    assert library.get_document(first["document_id"])["folder_id"] == folder["id"]
    selection = library.get_meeting_context("one")
    assert selection["selection_mode"] == "documents" and selection["selected_document_ids"] == []
    assert not library.search_for_meeting("one", "上线")
    second_project = library.create_project("第二个项目")
    second = archive_to_project(ctx, "one", ArchiveRequest(project_id=second_project["id"]))
    assert second["document_id"] != first["document_id"]
    assert second["user_version"] == first["user_version"]
    assert library.get_meeting_context("one")["project_id"] == second_project["id"]
    assert library.get_document(second["document_id"])["folder_id"] is None


@pytest.mark.parametrize("status", ["disabled", "deleted"])
def test_archiving_never_resurrects_withdrawn_document(archive, status):
    storage, library, ctx, project_id = archive
    draft(storage)
    req = ArchiveRequest(project_id=project_id)
    first = archive_to_project(ctx, "one", req)
    library.set_document_status(first["document_id"], status)
    with pytest.raises(HTTPException) as error:
        archive_to_project(ctx, "one", req)
    assert error.value.status_code == 409
    assert error.value.detail["code"] == "linked_document_unavailable"
    assert library.get_document(first["document_id"])["status"] == status
    assert library._conn.execute("SELECT count(*) FROM knowledge_documents").fetchone()[0] == 1
