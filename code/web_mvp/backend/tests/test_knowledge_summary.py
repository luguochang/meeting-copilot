"""A real SQLite knowledge repository and a fully local, controlled provider boundary."""

from contextlib import closing
import hashlib
import json
import sqlite3
import threading
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.application_schema import bootstrap_application_schema
from meeting_copilot_web_mvp.knowledge_api import mount_knowledge_api
from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository
from meeting_copilot_web_mvp.services import knowledge_summary as summaries
from meeting_copilot_web_mvp.services import knowledge_summary_worker as worker


@pytest.fixture
def library(tmp_path):
    with closing(KnowledgeRepository(tmp_path / "项目 资料.db")) as repository:
        summaries.configure_summary(None, repository)
        yield repository


def _draft(repo, content="周五发布 Orion-X，由张明负责，预算 15 万元。"):
    project = repo.create_project("灰度发布")
    doc = repo.create_document(project["id"], "交付决策")
    version = repo.add_version(doc["id"], content)
    return doc["id"], version["id"]


def _confirm(repo, doc, version):
    return repo.confirm_version(doc, version, expected_revision=repo.get_document(doc)["revision"])


def _wait(repo):
    with repo._lock:
        thread = repo.summary_queue._thread
    if thread:
        thread.join(timeout=4)
        assert not thread.is_alive()
    assert not repo.summary_queue._pending


def _provider(monkeypatch, fn):
    # No credentials, HTTP, filesystem configuration or ambient model selection.
    config = llm_service.LlmConfig("https://api.deepseek.com", "", "deepseek-flash")
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", lambda: config)
    monkeypatch.setattr(worker, "_completion", fn)


def _response():
    output = {"topic": "Orion-X", "conclusion": "周五发布", "key_terms": ["张明", "张明", "无此词"]}
    return {"choices": [{"message": {"content": json.dumps(output, ensure_ascii=False)}}]}


def test_extracts_headings_facts_and_entities_with_a_bounded_budget():
    text = "## 团队周报\n" + "例行讨论。" * 40 + "周五发布 Orion-X，张明负责。预算 15 万元。"
    data = summaries.extractive_summary("产品发布", text)
    assert data["summary_source"] == "extractive"
    assert 0 < len(data["summary_text"]) <= 220
    for term in ("产品发布", "团队周报", "周五发布", "Orion-X", "张明", "15 万元"):
        assert term in data["summary_text"]
    assert "Orion-X" in data["key_terms"] and "张明" in data["key_terms"]
    assert 0 < len(data["key_terms"]) <= 12
    long = summaries.extractive_summary("长文", "背景" * 700_000 + "。结论为停止灰度。")
    assert "停止灰度" in long["summary_text"] and len(long["summary_text"]) <= 220


def test_offline_insert_version_change_and_hash_refresh(library, monkeypatch):
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", lambda: None)
    monkeypatch.setattr(worker, "_completion", lambda *_: pytest.fail("no provider configured"))
    doc, first = _draft(library)
    draft = library.get_document(doc)
    assert draft["summary_source"] == "extractive" and draft["summary"]["version_id"] == first
    assert not library.search("Orion", project_id=draft["project_id"])
    initial = _confirm(library, doc, first)
    second = library.add_version(doc, "改为周六上线。")["id"]
    assert library.get_document(doc)["summary_text"] == initial["summary_text"]
    latest = _confirm(library, doc, second)
    assert latest["summary"]["version_id"] == second and "周六上线" in latest["summary_text"]
    assert library.list_documents(latest["project_id"])["items"][0]["summary"] == latest["summary"]
    updated = "随后确认延期到周一。"
    digest = hashlib.sha256(updated.encode()).hexdigest()
    with library._write():
        library._conn.execute("UPDATE knowledge_versions SET content=?, content_hash=? WHERE id=?",
                              (updated, digest, second))
    current = library.get_document(doc)
    assert current["summary"]["content_hash"] == digest and "周一" in current["summary_text"]
    assert "周五" in summaries.ensure_summary(library._conn, first)["summary_text"]
    renamed = library.update_document(doc, title="新项目计划")
    assert renamed["summary_text"].startswith("新项目计划") and "交付决策" not in renamed["summary_text"]


def test_manual_api_list_and_detail_carry_active_summary(library, tmp_path):
    app = FastAPI()
    mount_knowledge_api(app, library, tmp_path / "private")
    doc, version = _draft(library)
    project = _confirm(library, doc, version)["project_id"]
    with TestClient(app) as client:
        prefix = "/v2/knowledge"
        detail = client.get(f"{prefix}/documents/{doc}").json()["document"]
        listed = client.get(f"{prefix}/documents", params={"project_id": project}).json()["items"][0]
        assert detail["summary"]["version_id"] == version and "Orion-X" in detail["key_terms"]
        assert listed["summary_text"] == detail["summary_text"]


def test_async_upgrade_never_blocks_or_duplicates(library, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def refine(config, title, content):
        calls.append((title, content))
        entered.set()
        if not release.wait(4):
            raise TimeoutError()
        return _response()

    _provider(monkeypatch, refine)
    doc, version = _draft(library)
    assert not summaries.schedule_summary(library, version) and not calls
    try:
        start = time.monotonic()
        immediate = _confirm(library, doc, version)
        assert time.monotonic() - start < 2 and immediate["summary_source"] == "extractive"
        assert entered.wait(2)
        assert not summaries.schedule_summary(library, version)
        assert library.get_document(doc)["summary_source"] == "extractive"
    finally:
        release.set()
        _wait(library)
    final = library.get_document(doc)
    assert final["summary_source"] == "llm" and final["summary_text"] == "Orion-X。周五发布"
    assert final["key_terms"] == ["张明"] and len(calls) == 1
    assert not summaries.schedule_summary(library, version)


@pytest.mark.parametrize("case", ["timeout", "invalid_payload", "too_long", "config"])
def test_failure_keeps_extractive_without_provider_text_in_logs(library, monkeypatch, case):
    warnings = []

    def fail(*_):
        if case == "timeout":
            raise TimeoutError("sensitive provider output")
        if case == "too_long":
            raw = json.dumps(dict(topic="项目", conclusion="长" * 201, key_terms=[]))
            return {"choices": [{"message": {"content": raw}}]}
        return {}

    _provider(monkeypatch, fail)
    if case == "config":
        def invalid_config():
            raise ValueError()
        monkeypatch.setattr(llm_service.LlmConfig, "from_env", invalid_config)
    monkeypatch.setattr(worker._log, "warning", lambda event, **args: warnings.append((event, args)))
    doc, version = _draft(library)
    saved = _confirm(library, doc, version)
    _wait(library)
    assert library.get_document(doc)["summary"] == saved["summary"]
    assert saved["summary_source"] == "extractive"
    assert warnings[0][0] == "knowledge.summary.degraded"
    assert "sensitive provider output" not in str(warnings) and "Orion-X" not in str(warnings)


@pytest.mark.parametrize("case", ["version", "hash", "archived", "disabled", "provider_changed"])
def test_inflight_stale_completion_cannot_publish(library, monkeypatch, case):
    entered, release = threading.Event(), threading.Event()

    def blocked(*_):
        entered.set()
        release.wait(4)
        return _response()

    _provider(monkeypatch, blocked)
    doc, version = _draft(library)
    _confirm(library, doc, version)
    try:
        assert entered.wait(2)
        current = library.get_document(doc)
        if case == "version":
            monkeypatch.setattr(llm_service.LlmConfig, "from_env", lambda: None)
            _confirm(library, doc, library.add_version(doc, "周二发布。")["id"])
        elif case == "hash":
            library._conn.execute("UPDATE knowledge_versions SET content_hash='new' WHERE id=?", (version,))
        elif case == "archived":
            library.update_project(current["project_id"], archived=True)
        elif case == "disabled":
            library.update_document(doc, status="disabled")
        else:
            generation = llm_service.runtime_config_generation()
            monkeypatch.setattr(llm_service, "runtime_config_generation", lambda: generation + 1)
    finally:
        release.set()
        _wait(library)
    assert library._conn.execute("SELECT COUNT(*) FROM knowledge_document_summaries "
                                 "WHERE summary_source='llm'").fetchone()[0] == 0


def test_confirm_in_archive_transaction_defers_to_explicit_opt_in(library, monkeypatch):
    calls = []
    _provider(monkeypatch, lambda *_: calls.append(1) or _response())
    doc, version = _draft(library)
    with library._write():
        _confirm(library, doc, version)
        assert not summaries.schedule_summary(library, version)
    assert not calls and not library.summary_queue._pending
    assert summaries.schedule_summary(library, version)
    _wait(library)
    assert len(calls) == 1


def _old_library(database):
    bootstrap_application_schema(database)
    text = "项目预算为十五万元。"
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("INSERT INTO knowledge_projects(id,name,created_at_ms,updated_at_ms) VALUES ('p','项目',1,2)")
        conn.execute("INSERT INTO knowledge_documents(id,project_id,kind,title,active_version_id,status,created_at_ms,"
                     "updated_at_ms) VALUES ('d','p','note','合同','v','active',1,2)")
        conn.execute("INSERT INTO knowledge_versions(id,document_id,number,content,content_hash,origin,confirmed_at_ms,"
                     "created_at_ms) VALUES ('v','d',1,?,?,'user',2,1)", (text, hashlib.sha256(text.encode()).hexdigest()))
        conn.execute("INSERT INTO knowledge_spans VALUES ('s','v',0,?,'{}')", (text,))
        conn.execute("INSERT INTO knowledge_search VALUES ('d','v','s','合同','预算 十五')")
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_document_summaries'").fetchone()


def _rows(connection):
    return {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
            for table in ("knowledge_projects", "knowledge_documents", "knowledge_versions", "knowledge_spans",
                          "knowledge_search")}


def test_real_legacy_sqlite_backup_backfills_once_without_changing_any_rows(tmp_path):
    source, copy = tmp_path / "old.db", tmp_path / "copy.db"
    _old_library(source)
    with closing(sqlite3.connect(source)) as old, closing(sqlite3.connect(copy)) as new:
        old.backup(new)
        before = _rows(old)
        version = old.execute("PRAGMA user_version").fetchone()[0]
    summaries_seen = []
    for _ in range(2):
        with closing(KnowledgeRepository(copy)) as repo:
            assert _rows(repo._conn) == before
            assert repo._conn.execute("PRAGMA user_version").fetchone()[0] == version
            assert repo._conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not repo._conn.execute("PRAGMA foreign_key_check").fetchall()
            summary = repo.get_document("d")["summary"]
            assert "十五万元" in summary["summary_text"] and summary["summary_source"] == "extractive"
            summaries_seen.append(summary)
            assert repo.search("预算", project_id="p")
    assert summaries_seen[0] == summaries_seen[1]


@pytest.mark.parametrize("protocol", ["chat_completions", "responses"])
def test_summary_uses_existing_protocol_without_network(library, monkeypatch, protocol):
    deepseek = protocol == "chat_completions"
    origin = "https://api.deepseek.com" if deepseek else "https://relay.invalid"
    model = "deepseek-flash" if deepseek else "example-text"
    config = llm_service.LlmConfig(origin, "", model, api_style=protocol)
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", lambda: config)
    requests = []

    def local_response(_client, url, _headers, body):
        requests.append((url, body))
        fixture = _response()
        if not deepseek:
            fixture = {"output_text": fixture["choices"][0]["message"]["content"]}
        return httpx.Response(200, json=fixture)

    monkeypatch.setattr(llm_service, "_provider_post", local_response)
    doc, version = _draft(library)
    _confirm(library, doc, version)
    _wait(library)
    assert library.get_document(doc)["summary_source"] == "llm"
    assert len(requests) == 1
    url, body = requests[0]
    assert body["model"] == model
    if deepseek:
        assert url == origin + "/v1/chat/completions"
        assert body["thinking"] == {"type": "disabled"} and body["max_tokens"] == 400
    else:
        assert url == origin + "/v1/responses"
        assert body["store"] is False and "thinking" not in body and body["max_output_tokens"] == 400


@pytest.mark.parametrize("granted", [True, False])
def test_summary_observes_normal_budget_and_usage_policy(library, monkeypatch, granted):
    calls, ledger = [], []

    class Context:
        def _enforce_llm_budget(self, session, **kwargs):
            if not granted:
                raise PermissionError()

        def _record_llm_usage(self, session, **kwargs):
            ledger.append((session, kwargs["purpose"], kwargs["usage"]["total_tokens"]))

    def gateway(*_):
        calls.append(1)
        return {**_response(), "usage": {"total_tokens": 11}}

    _provider(monkeypatch, gateway)
    library.summary_queue.context = Context()
    doc, version = _draft(library)
    saved = _confirm(library, doc, version)
    _wait(library)
    assert len(calls) == int(granted)
    assert ledger == ([(saved["project_id"], "knowledge_summary", 11)] if granted else [])
    assert library.get_document(doc)["summary_source"] == ("llm" if granted else "extractive")
