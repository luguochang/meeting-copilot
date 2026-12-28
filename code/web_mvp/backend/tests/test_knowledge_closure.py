"""HTTP contracts on real SQLite, with provider calls disabled."""
from __future__ import annotations

import time

from fastapi.testclient import TestClient
import pytest

from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.knowledge_context import (
    format_source_evidence, retrieve_meeting_knowledge, source_evidence_state,
)


PROJECTS = "/v2/knowledge/projects"
ARCHIVE = "/v2/meetings/first/archive-to-project"
FINAL = "/v2/meetings/first/documents/minutes"
OVERVIEW = "这个项目目前什么进度？"
BODY = "星桥ZK721 上线窗口定为周五，林舟周四完成流量核验。"


def _meeting(app, mid, now, title):
    store = app.state.v2_persistence
    store.create_meeting(meeting_id=mid, title=title, now_ms=now)
    store.commit_final_and_enqueue(
        meeting_id=mid, final_id=f"final-{mid}", segment_id=f"seg-{mid}", text=BODY,
        normalized_text=BODY, source_track="microphone", started_at_ms=0, ended_at_ms=900,
        evidence_hash=f"evidence-{mid}", now_ms=now + 1, enqueue_answer=False,
    )
    store.end_meeting(meeting_id=mid, now_ms=now + 2)


def _draft(app, mid="first", now=500):
    actions = [{"item": "流量核验", "owner": "林舟", "deadline": "周四"},
               {"item": "已完成原型", "status": "done"}]
    return app.state.v2_persistence.save_ai_generated_document(
        meeting_id=mid, document_kind="minutes", author="local-fixture", now_ms=now,
        content={"markdown": BODY, "structured": {"action_items": actions}},
    )


@pytest.fixture
def workspace(tmp_path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app, base_url="http://127.0.0.1:8782") as client:
        _meeting(app, "first", 100, "首场发布评审")
        _draft(app)
        project = client.post(PROJECTS, json={"name": "星桥", "description": "版本发布"}).json()["project"]
        yield client, app.state.knowledge_repository, project["id"]


def _archive(client, project, **options):
    response = client.post(ARCHIVE, json={"project_id": project, **options})
    assert response.status_code == 200, response.text
    return response.json()


def _bind(client, mid, pid, **extras):
    result = client.put(f"/v2/knowledge/meetings/{mid}/context", json={"project_id": pid, **extras})
    assert result.status_code == 200, result.text


def _brief(client, pid):
    response = client.get(f"{PROJECTS}/{pid}/briefing")
    assert response.status_code == 200, response.text
    return response.json()


def _second(client, pid):
    assert client.post("/v2/meetings", json={"meeting_id": "next", "title": "下一场"}).status_code == 201
    _bind(client, "next", pid)


def _sources(repo):
    precise = retrieve_meeting_knowledge(repo, "next", "ZK721")
    broad = retrieve_meeting_knowledge(repo, "next", OVERVIEW)
    assert precise[0]["retrieval_mode"] == "fts5_span"
    assert "周五" in precise[0]["quote"]
    assert any(row["retrieval_mode"] == "document_summary" and "周五" in row["quote"] for row in broad)
    assert "周五" in format_source_evidence(broad)
    for item in [*precise, *broad]:
        assert item["source_meeting_id"] == "first"
        assert all(item[key] for key in ("source_type", "document_id", "title", "project_id", "version", "quote"))
        assert source_evidence_state(repo._conn, "next", [item]) == "valid"
    return precise, broad


def test_archive_brief_and_answer_two_meetings(workspace):
    client, repo, pid = workspace
    archived = _archive(client, pid)
    assert archived["confirmed"] and not archived["already_archived"]
    assert archived["summary"]["summary_source"] == "extractive"
    assert archived["summary"]["version_id"] == archived["version_id"]
    assert archived["reconcile_job_id"] is None
    again = _archive(client, pid)
    assert again == {**archived, "already_archived": True}
    assert repo._conn.execute("SELECT count(*) FROM knowledge_documents").fetchone()[0] == 1
    assert repo._conn.execute("SELECT count(*) FROM knowledge_versions").fetchone()[0] == 1
    assert repo._conn.execute("SELECT count(*) FROM knowledge_search").fetchone()[0] == 1
    history = client.get(f"{PROJECTS}/{pid}/meetings").json()["items"]
    assert len(history) == 1
    row = history[0]
    assert (row["meeting_id"], row["title"], row["created_at_ms"], row["status"]) == ("first", "首场发布评审", 100, "ended")
    assert row["has_user_final"] and row["has_minutes"] and row["transcript_segment_count"] == 1
    assert row["archived_document_id"] == archived["document_id"] and row["archived_at_ms"]
    assert row["open_action_count"] == 1
    start = time.perf_counter()
    brief = _brief(client, pid)
    print("briefing_ms", round((time.perf_counter() - start) * 1000, 3))
    assert brief["meeting_count"] == brief["document_count"] == 1
    assert brief["needs_review_count"] == 0 and brief["project"]["name"] == "星桥"
    assert brief["key_documents"][0]["summary_text"] == brief["latest_meeting"]["summary_text"]
    assert "周五" in brief["latest_meeting"]["summary_text"]
    task, = brief["open_action_items"]
    assert (task["owner"], task["deadline"], task["text"]) == ("林舟", "周四", "流量核验")
    assert not brief["confirmed_decisions"]
    assert repo._conn.execute("SELECT count(*) FROM project_state_items").fetchone()[0] == 0
    _second(client, pid)
    _sources(repo)
    assert _brief(client, pid)["meeting_count"] == 2
    assert _brief(client, pid)["latest_meeting"]["meeting_id"] == "next"


@pytest.mark.parametrize("case", ["edit", "switch_source_project", "restrict_reader"])
def test_archived_source_is_revoked(workspace, case):
    client, repo, pid = workspace
    _archive(client, pid)
    _second(client, pid)
    precise, broad = _sources(repo)
    if case == "edit":
        version = client.get(f"{FINAL}/revisions").json()["revisions"][0]["revision"]
        response = client.patch(FINAL, json={"expected_revision": version, "content_json": {"markdown": "改为周六。"}})
        assert response.status_code == 200
    elif case == "switch_source_project":
        _bind(client, "first", repo.create_project("另外的范围")["id"])
    else:
        _bind(client, "next", pid, document_ids=[])
    for entry in [*precise, *broad]:
        assert source_evidence_state(repo._conn, "next", [entry]) == "stale"
    assert not retrieve_meeting_knowledge(repo, "next", OVERVIEW)
    brief = _brief(client, pid)
    if case == "restrict_reader":
        assert brief["needs_review_count"] == 0
    else:
        assert brief["needs_review_count"] == 1
        assert brief["key_documents"] == brief["open_action_items"] == []


def test_scope_and_archive_pagination_before_limit(workspace):
    client, repo, pid = workspace
    first = _archive(client, pid)
    other = repo.create_project("新项目")["id"]
    _bind(client, "first", other)
    _second(client, pid)
    _meeting(client.app, "not-selected", 500, "不相关")
    assert _brief(client, pid)["meeting_count"] == 2
    assert _brief(client, other)["meeting_count"] == 1
    first_page = client.get(f"{PROJECTS}/{pid}/meetings", params={"limit": 1}).json()
    assert first_page["has_more"] and first_page["items"][0]["meeting_id"] == "next"
    last_page = client.get(f"{PROJECTS}/{pid}/meetings", params={"cursor": first_page["next_cursor"]}).json()
    assert not last_page["has_more"]
    assert last_page["items"][0]["archived_document_id"] == first["document_id"]
    assert client.get(f"{PROJECTS}/{pid}/meetings", params={"offset": 1}).json() == last_page
    home = client.get("/v2/meetings").json()["meetings"]
    assert next(m for m in home if m["id"] == "first")["project_name"] == "新项目"
    page = client.get("/v2/meetings", params={"limit": 1, "project_id": pid}).json()
    tail = client.get("/v2/meetings", params={**page["next_cursor"], "project_id": pid}).json()
    items = page["meetings"] + tail["meetings"]
    assert len(items) == 2 and {m["id"] for m in items} == {"first", "next"}
    assert all(m["project_id"] == pid and m["project_name"] == "星桥" for m in items)
    assert client.get("/v2/meetings", params={"project_id": "missing"}).json()["meetings"] == []


def test_unconfirmed_archive_is_not_available_or_billable(workspace, monkeypatch):
    client, repo, pid = workspace
    calls = []
    monkeypatch.setattr(repo.summary_queue, "submit", calls.append)
    declined = client.post(ARCHIVE, json={"project_id": pid, "accept_ai_draft_as_final": False})
    assert declined.status_code == 409 and "人工终稿" in declined.json()["detail"]["message"]
    assert repo.get_meeting_context("first")["project_id"] is None
    created = _archive(client, pid, confirm_available=False, trigger_summary=False)
    assert not created["confirmed"] and created["summary"]["summary_text"]
    brief = _brief(client, pid)
    assert not brief["key_documents"] and not brief["open_action_items"]
    _second(client, pid)
    assert not retrieve_meeting_knowledge(repo, "next", OVERVIEW)
    confirmed = _archive(client, pid, trigger_summary=False)
    assert confirmed["already_archived"] and confirmed["confirmed"]
    assert not calls
    _sources(repo)


def test_read_only_briefing_explicit_outcomes_take_precedence(workspace, monkeypatch):
    client, repo, pid = workspace
    _archive(client, pid, trigger_summary=False)
    state = client.app.state.project_outcomes
    decision = state.create(pid, kind="decision", text="同意小流量发布", source_meeting_id="first",
                            expected_project_revision=repo.get_project(pid)["revision"])
    state.create(pid, kind="task", text="流量核验", status="done", source_meeting_id="first",
                 expected_project_revision=repo.get_project(pid)["revision"])
    monkeypatch.setattr(repo.summary_queue, "submit", lambda _: pytest.fail("briefing must never schedule a model"))
    before = repo._conn.total_changes
    briefing = _brief(client, pid)
    assert briefing["confirmed_decisions"][0]["id"] == decision["id"]
    assert not briefing["open_action_items"]
    assert repo._conn.total_changes == before


def test_closure_origin_storage_and_input_guards(workspace):
    client, repo, pid = workspace
    for route in (f"{PROJECTS}/{pid}/briefing", f"{PROJECTS}/{pid}/meetings", "/v2/meetings", ARCHIVE):
        method = "POST" if route == ARCHIVE else "GET"
        payload = {"json": {"project_id": pid}} if method == "POST" else {}
        for origin in ("https://untrusted.invalid", "http://127.0.0.1:5000", "null"):
            assert client.request(method, route, headers={"origin": origin}, **payload).status_code == 403
    assert not repo.list_documents(pid)["items"]
    assert client.get(f"{PROJECTS}/missing/briefing").status_code == 404
    assert client.get(f"{PROJECTS}/{pid}/meetings", params={"cursor": "bad"}).status_code == 400
    assert client.post(ARCHIVE, json={"project_id": pid, "confirm_available": "true"}).status_code == 422
    assert client.post(ARCHIVE, json={"project_id": pid}, headers={"origin": "http://127.0.0.1:8782"}).status_code == 200

def test_archive_and_async_upgrade_with_real_workspace_budget(workspace, monkeypatch):
    from threading import Event

    from meeting_copilot_web_mvp import llm_service
    from meeting_copilot_web_mvp.services import knowledge_summary_worker as worker

    client, repo, pid = workspace
    started, release = Event(), Event()
    config = llm_service.LlmConfig("https://api.deepseek.com", "", "deepseek-flash")
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", lambda: config)

    def local_only(config, title, content):
        started.set()
        assert release.wait(8)
        result = '{"topic":"星桥ZK721","conclusion":"周五上线","key_terms":["林舟"]}'
        return {"choices": [{"message": {"content": result}}]}

    monkeypatch.setattr(worker, "_completion", local_only)
    try:
        archived = _archive(client, pid)
        assert archived["summary"]["summary_source"] == "extractive"
        assert started.wait(3)
        assert _brief(client, pid)["key_documents"][0]["summary_source"] == "extractive"
        _second(client, pid)
        old = retrieve_meeting_knowledge(repo, "next", OVERVIEW)
        assert any(item["retrieval_mode"] == "document_summary" for item in old)
    finally:
        release.set()
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        if repo.get_document(archived["document_id"])["summary_source"] == "llm":
            break
        time.sleep(0.02)
    updated = _brief(client, pid)["key_documents"][0]
    assert updated["summary_source"] == "llm"
    assert updated["version_id"] == archived["version_id"] and updated["key_terms"] == ["林舟"]
    assert source_evidence_state(repo._conn, "next", old) == "stale"


def test_endpoint_protects_origin_and_explains_invalid_confirmation(workspace):
    client, _, pid = workspace
    for json_body in ({"project_id": pid, "confirm_available": "true"}, {"project_id": ""}):
        response = client.post(ARCHIVE, json=json_body)
        assert response.status_code == 422 and "请" in response.json()["detail"]["message"]
    assert client.post(ARCHIVE, json={"project_id": pid}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.get(f"{PROJECTS}/{pid}/meetings", headers={"origin": "https://127.0.0.1:8782"}).status_code == 403
    assert _brief(client, pid)["meeting_count"] == 0
