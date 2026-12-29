"""Exercise the v2 host on real SQLite contexts, without a network or a production database."""
import json

import pytest

from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository
from meeting_copilot_web_mvp.pi_evidence_registry import PiEvidenceRegistry
from meeting_copilot_web_mvp.services.pi_host_tools import host_tool_policy
from meeting_copilot_web_mvp.v2_persistence import V2Persistence


def _confirm(library, project_id, title, body):
    doc = library.create_document(project_id, title)
    v = library.add_version(doc["id"], body, origin="user", expected_revision=doc["revision"])
    return library.confirm_version(doc["id"], v["id"], expected_revision=library.get_document(doc["id"])["revision"])


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "private.db"
    store = V2Persistence(path)
    library = KnowledgeRepository(path)
    try:
        area = library.create_project("新版本发布")["id"]
        other = library.create_project("独立项目")["id"]
        _confirm(library, other, "灰度", "灰度仅限内部用户。")
        for index, mid in enumerate(("previous", "live"), 1):
            store.create_meeting(meeting_id=mid, title="议程" + str(index), now_ms=index * 1000)
            library.bind_meeting_context(mid, area)
        registry = PiEvidenceRegistry(store, meeting_id="live", knowledge_repository=library)
        yield registry, library, area, other
    finally:
        library.close()
        store.close()


def test_lookup_is_scoped_bounded_and_invalidates_without_dropping_card(project):
    registry, library, area, other = project
    for i in range(4):
        _confirm(library, area, f"规则{i}", "灰度先向5%用户开放。" * 50)
    notices = []
    tools = registry.copilot_tools(lambda: notices.append("looking_up_knowledge"))
    results = tools.call("lookup_project_knowledge", {"query": "灰度"})
    assert notices == ["looking_up_knowledge"]
    assert len(results) == 3 and len(json.dumps(results, ensure_ascii=False)) <= 1200
    assert all("5%" in row["text"] and "内部用户" not in row["text"] for row in results)
    reply = {"intervention": {"body": "先确认灰度范围", "evidence_refs": ["【K1】", "invented"]}}
    tools.bind(reply, {})
    assert reply["host_source_evidence"][0]["project_id"] == area
    assert reply["intervention"]["grounding_mode"] == "grounded"
    library.bind_meeting_context("live", other)
    assert tools.call("lookup_project_knowledge", {"query": "灰度"}) == []
    tools.bind(reply, {})
    assert not reply["host_source_evidence"]
    assert reply["intervention"]["grounding_mode"] == "reference"
    assert reply["intervention"]["body"] == "先确认灰度范围"


def test_briefing_excludes_current_and_respects_selection(project):
    registry, library, area, other = project
    tools = registry.copilot_tools()
    [snapshot] = tools.call("get_project_briefing", {})
    assert snapshot == {"latest_meeting": {"title": "议程1", "summary_text": ""},
                        "open_action_items": [], "confirmed_decisions": []}
    with pytest.raises(ValueError):
        tools.call("get_project_briefing", {"project_id": other})
    with pytest.raises(ValueError):
        tools.call("lookup_project_knowledge", {"query": "灰度", "meeting_id": "previous"})
    library.bind_meeting_context("live", area, document_ids=[])
    tools = registry.copilot_tools()
    assert tools.call("get_project_briefing", {}) == []
    assert tools.call("lookup_project_knowledge", {"query": "灰度"}) == []


def test_card_never_trusts_foreign_sources_or_unseen_segments(project):
    registry, *_ = project
    response = {"intervention": {"source_evidence": [{"quote": "invented"}], "evidence_refs": ["x", "y"]}}
    registry.copilot_tools().bind(response, {"new_paragraphs": [{"id": "x", "text": "灰度先开放多少？"}]})
    assert response["intervention"]["source_evidence"] == []
    assert response["intervention"]["evidence_segment_ids"] == ["x"]
    assert response["intervention"]["grounding_mode"] == "grounded"


def test_v2_has_a_separate_allowlist_and_budget():
    names, limit = host_tool_policy({"coach_profile": "copilot_v2"})
    assert names == {"lookup_project_knowledge", "get_project_briefing"} and limit == 2
    for mode in ("legacy", "participation"):
        assert names.isdisjoint(host_tool_policy({"coach_profile": mode})[0])

def test_unbound_project_never_advertises_an_empty_search_channel(project):
    registry, library, area, _ = project
    assert registry.copilot_tools().has_scope
    library.bind_meeting_context("live", area, document_ids=[])
    assert not registry.copilot_tools().has_scope
    library.bind_meeting_context("live", None)
    assert not registry.copilot_tools().has_scope
