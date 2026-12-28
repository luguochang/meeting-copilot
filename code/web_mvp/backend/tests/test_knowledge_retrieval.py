"""Offline Step 4A tests against the real application schema, FTS5 index and answer evidence barrier."""
from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from meeting_copilot_web_mvp.knowledge_context import (
    format_source_evidence,
    retrieve_meeting_knowledge,
    source_evidence_state,
)
from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository, KnowledgeScopeError
from meeting_copilot_web_mvp.project_outcomes import ProjectOutcomes
from meeting_copilot_web_mvp.services.knowledge_retrieval import current_outcomes
from meeting_copilot_web_mvp.v2_persistence import V2Persistence

OVERVIEW = "这个项目目前什么进度？"


def _seed(store, library):
    project = library.create_project("试点")["id"]
    for meeting in ("previous", "next"):
        store.create_meeting(meeting_id=meeting, title=meeting, now_ms=100)
        library.bind_meeting_context(meeting, project)
    return project


@pytest.fixture
def scope(tmp_path):
    store = V2Persistence(tmp_path / "scope.db")
    library = KnowledgeRepository(store.database_path)
    try:
        yield store, library, _seed(store, library)
    finally:
        library.close()
        store.close()


def _doc(library, project, content="Orchid7 定于周五上线。", *, folder=None, confirm=True, title="上线方案"):
    document = library.create_document(project, title, folder_id=folder, source_meeting_id="previous")
    version = library.add_version(document["id"], content, origin="user")
    if not confirm:
        return document
    return library.confirm_version(document["id"], version["id"], expected_revision=2)


def _item(library, project, *, kind="decision", text="本周启动灰度", **kwargs):
    return ProjectOutcomes(library).create(
        project, kind=kind, text=text, expected_project_revision=library.get_project(project)["revision"],
        source_meeting_id="previous", **kwargs,
    )


def _evidence(library, question=OVERVIEW):
    return retrieve_meeting_knowledge(library, "next", question)


def test_fts5_remains_primary_and_no_global_fallback(scope):
    store, library, project = scope
    selected = _doc(library, project)
    _doc(library, project, "Orchid7 不能发布。", confirm=False)
    _doc(library, library.create_project("另一组")["id"], "Orchid7 暂停开发。")
    fts = _evidence(library, "Orchid7")
    assert len(fts) == 1 and fts[0]["retrieval_mode"] == "fts5_span"
    assert fts[0]["source_meeting_id"] == "previous" and fts[0]["document_id"] == selected["id"]
    assert _evidence(library, "NeverSeenAlias") == []
    summary, = _evidence(library)
    assert summary["retrieval_mode"] == "document_summary" and summary["summary_source"] == "extractive"
    assert summary["source_meeting_id"] == "previous" and summary["document_id"] == selected["id"]
    assert summary["version_id"] == selected["active_version_id"] and "周五上线" in summary["quote"]
    assert source_evidence_state(store._conn, "next", [summary]) == "valid"
    assert retrieve_meeting_knowledge(library, "next", OVERVIEW, include_fallback=False) == []
    library.bind_meeting_context("next", project, document_ids=[])
    assert _evidence(library) == [] and source_evidence_state(store._conn, "next", fts) == "stale"
    assert source_evidence_state(store._conn, "next", [summary]) == "stale"
    with pytest.raises(KnowledgeScopeError):
        library.read_source(summary["source_id"], meeting_id="next")


def test_sparse_fts_keeps_both_summary_and_state_despite_weak_keyword_noise(scope):
    store, library, project = scope
    for n in range(8):
        _doc(library, project, f"这个阶段的内容 {n}")
    _item(library, project, text="决定先试用一周。")
    _item(library, project, kind="task", text="核对预算", owner="赵方", due="周一")
    _item(library, project, kind="task", text="已结束任务", status="done")
    _item(library, project, kind="task", text="已撤销任务", status="cancelled")
    evidence = _evidence(library)
    assert {"fts5_span", "project_state", "document_summary"} == {x["retrieval_mode"] for x in evidence}
    prompt = format_source_evidence(evidence)
    assert "试用一周" in prompt and "赵方" in prompt and "周一" in prompt
    assert "已结束任务" not in prompt and "已撤销任务" not in prompt
    assert "资料摘要（非原文）" in prompt and source_evidence_state(store._conn, "next", evidence) == "valid"
    for item in evidence:
        assert f"[资料:{item['source_id']}]" in prompt
        assert library.read_source(item["source_id"], meeting_id="next")["quote"] == item["quote"]


@pytest.mark.parametrize("change", ["replace", "disable", "move", "scope", "confirm", "archive", "summary"])
def test_derived_references_invalidate_without_global_reconciliation(scope, change):
    store, library, project = scope
    parent = library.create_folder(project, "甲")
    child = library.create_folder(project, "乙", parent_id=parent["id"])
    doc = _doc(library, project, folder=child["id"])
    _doc(library, project, "项目机密不能透露。")
    ref = library.search("Orchid7", project_id=project)[0]
    _item(library, project, source_refs=[ref])
    _item(library, project, text="不能越过文件夹")
    library.bind_meeting_context("next", project, folder_id=parent["id"], document_ids=[doc["id"]])
    before = _evidence(library, "上次决定了什么？")
    assert [r["retrieval_mode"] for r in before] == ["project_state", "document_summary"]
    assert source_evidence_state(store._conn, "next", before) == "valid"
    if change == "replace":
        newer = library.add_version(doc["id"], "Orchid7 延期。")
        assert source_evidence_state(store._conn, "next", before) == "valid"
        library.confirm_version(doc["id"], newer["id"], expected_revision=doc["revision"] + 1)
        assert "延期" in format_source_evidence(_evidence(library))
    elif change == "disable":
        library.set_document_status(doc["id"], "disabled", expected_revision=doc["revision"])
    elif change == "move":
        library.move_document(doc["id"], None, expected_revision=doc["revision"])
    elif change == "scope":
        library.bind_meeting_context("next", library.create_project("空")["id"])
    elif change == "confirm":
        library._conn.execute("UPDATE knowledge_versions SET confirmed_at_ms=NULL WHERE id=?", (ref["version_id"],))
    elif change == "archive":
        library._conn.execute("UPDATE knowledge_projects SET archived_at_ms=2 WHERE id=?", (project,))
    else:
        library._conn.execute("UPDATE knowledge_document_summaries SET summary_text='已重写' WHERE version_id=?",
                              (ref["version_id"],))
        before = before[-1:]
    for item in before:
        assert source_evidence_state(store._conn, "next", [item]) == "stale"
        with pytest.raises(KnowledgeScopeError):
            library.read_source(item["source_id"], meeting_id="next")
    if change not in {"replace", "summary"}:
        assert _evidence(library) == []


def test_budget_quoted_metadata_and_stale_action(scope):
    store, library, project = scope
    _doc(library, project)
    for n in range(8):
        _item(library, project, kind="task", text=str(n) + "测" * 1800)
        _item(library, project, text=str(n) + "试" * 1800)
    before = library._conn.total_changes
    result = _evidence(library)
    assert library._conn.total_changes == before
    assert len(result) <= 6 and sum(len(i["quote"]) for i in result) <= 3600
    assert max(len(i["quote"]) for i in result) <= 900
    assert source_evidence_state(store._conn, "next", result) == "valid"
    for item in result:
        for field in ("source_id", "source_type", "document_id", "source_meeting_id", "project_id", "version_id",
                      "quote", "content_hash", "version", "title", "locator", "retrieval_mode"):
            forged = {**item, field: "invalid"}
            assert source_evidence_state(store._conn, "next", [forged]) == "stale"
    task = next(r for r in result if r["locator"].get("kind") == "task")
    ProjectOutcomes(library).update(task["locator"]["item_id"], {"status": "done"}, expected_revision=task["version"],
                                    expected_project_revision=library.get_project(project)["revision"])
    assert source_evidence_state(store._conn, "next", [task]) == "stale"


@pytest.mark.parametrize("source", ["review_document", "meeting_entity"])
def test_direct_outcomes_are_only_available_for_project_scope_and_current_sources(scope, source):
    store, library, project = scope
    doc = _doc(library, project)
    if source == "review_document":
        final = store.save_user_final_document(meeting_id="previous", document_kind="minutes",
                                               content={"markdown": "采用蓝色。"}, expected_revision=0, now_ms=120)
        identity = final["document_id"]
    else:
        identity = "fact"
        store.create_user_entity(meeting_id="previous", entity_id=identity, kind="decision_candidate",
                                 text="采用蓝色。", evidence=[], now_ms=120)
        store.set_entity_status(meeting_id="previous", entity_id=identity, status="confirmed", now_ms=124)
    ref = ProjectOutcomes(library).source(identity, project, source_type=source, meeting_id="previous")
    _item(library, project, text="采用蓝色。", source_refs=[ref])
    library.bind_meeting_context("next", project, document_ids=[doc["id"]])
    assert "蓝色" not in format_source_evidence(_evidence(library))
    library.bind_meeting_context("next", project)
    state = next(x for x in _evidence(library) if x["retrieval_mode"] == "project_state")
    assert source_evidence_state(store._conn, "next", [state]) == "valid"
    library.bind_meeting_context("previous", library.create_project("其他")["id"])
    assert source_evidence_state(store._conn, "next", [state]) == "stale"
    assert current_outcomes(library._conn, library.get_meeting_context("next")) == []


def test_ask_stream_receives_scoped_summary_and_project_state_and_preserves_source_on_note(tmp_path, monkeypatch):
    from meeting_copilot_web_mvp import llm_service
    from meeting_copilot_web_mvp.app import create_app
    from meeting_copilot_web_mvp.streaming_llm_provider import OpenAICompatibleStreamingProvider, TransportMode

    app = create_app(data_dir=tmp_path)
    store, library = app.state.v2_persistence, app.state.knowledge_repository
    project = _seed(store, library)
    _doc(library, project)
    decision = _item(library, project)
    captured = []

    async def complete(self, messages, **kwargs):
        captured.extend(messages)
        return SimpleNamespace(content="本周启动灰度。", usage=None, transport_mode=TransportMode.STREAMING)

    config = llm_service.LlmConfig(base_url="http://127.0.0.1:1", api_key=uuid4().hex, model="fixture")
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda cls: config))
    monkeypatch.setattr(OpenAICompatibleStreamingProvider, "complete", complete)
    with TestClient(app) as client:
        response = client.post("/v2/meetings/next/ask/stream", json={"scope": "project", "question": OVERVIEW})
        assert response.status_code == 200 and "本周启动灰度" in response.text
        assert "Orchid7" in captured[-1]["content"] and "本周启动灰度" in captured[-1]["content"]
        message = client.get("/v2/meetings/next/ask/threads").json()["threads"][0]["messages"][-1]
        assert message["evidence_status"] == "valid"
        assert {ref["retrieval_mode"] for ref in message["evidence"]} == {"document_summary", "project_state"}
        for ref in message["evidence"]:
            path = "/v2/knowledge/sources/" + ref["source_id"]
            assert client.get(path, params={"meeting_id": "next"}).json()["source"]["quote"] == ref["quote"]
        note = store.create_note(note_id="memo", meeting_id="next", title="跟进", body="本周启动灰度。", source_kind="ask_ai",
                                 source_message_id=message["message_id"], evidence=[], now_ms=400)
        assert note["source_evidence"] == message["evidence"]
        ProjectOutcomes(library).update(decision["id"], {"text": "暂缓"}, expected_revision=1,
                                        expected_project_revision=library.get_project(project)["revision"])
        assert store.get_note("memo")["evidence_status"] == "stale"
