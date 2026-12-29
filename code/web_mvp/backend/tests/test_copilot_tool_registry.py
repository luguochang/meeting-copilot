"""The local retrieval pipeline must preserve its one-tool budget and evidence scope."""
import asyncio
from unittest.mock import Mock

import pytest

from meeting_copilot_web_mvp.llm_service import LlmConfig
from meeting_copilot_web_mvp.services import copilot_v2_engine
from meeting_copilot_web_mvp.services.copilot_tools_registry import (
    CopilotToolContext,
    CopilotToolRegistry,
    default_registry,
)
from meeting_copilot_web_mvp.services.pi_copilot_tools import CopilotTools


def _tools(scope=None):
    tools = Mock(has_scope=bool(scope), scope=scope)
    tools.call.return_value = [{"text": "片段"}]
    return tools


def test_defaults_do_nothing_without_scope_or_usable_query():
    assert set(default_registry.names) == {"lookup_project_knowledge", "get_project_briefing"}
    for tools, request in [(_tools(), "上次遗留"), (_tools({"selection_mode": "project"}), " ")]:
        ctx = CopilotToolContext.build(tools, [], request)
        assert asyncio.run(default_registry.run(ctx)).names == []
        tools.call.assert_not_called()


@pytest.mark.parametrize("mode,folder,expected", [
    ("project", None, "get_project_briefing"),
    ("project", "folder", "lookup_project_knowledge"),
    ("documents", None, "lookup_project_knowledge"),
])
def test_briefing_respects_scope(mode, folder, expected):
    tools = _tools({"selection_mode": mode, "folder_id": folder})
    ctx = CopilotToolContext.build(tools, [{"text": "背景"}], "上次遗留")
    result = asyncio.run(default_registry.run(ctx))
    assert result.names == [expected]
    assert result.knowledge == [{"text": "片段"}]
    args = {} if expected == "get_project_briefing" else {"query": "上次遗留 背景"}
    tools.call.assert_called_once_with(expected, args)


def test_query_uses_only_last_three_segments_and_prioritizes_manual_text():
    tools = _tools({"selection_mode": "project"})
    rows = [{"text": text} for text in ("超出范围", "乙", "丙", "甲" * 250)]
    assert CopilotToolContext.build(tools, rows, "我可以问什么").query == "甲" * 200
    assert CopilotToolContext.build(tools, rows, "查").query == "查 乙 丙 " + "甲" * 194


class Glossary:
    name = "glossary"
    description = "提供概念背景"

    def should_run(self, ctx):
        return ctx.request == "解释术语"

    def execute(self, ctx):
        return [{"text": "内置词典条目"}]


def test_dynamic_registration_takes_precedence_and_can_be_removed():
    registry = CopilotToolRegistry()
    registry.register(Glossary())
    with pytest.raises(ValueError):
        registry.register(Glossary())
    tools = _tools({"selection_mode": "project"})
    ctx = CopilotToolContext.build(tools, [], "解释术语")
    assert asyncio.run(registry.run(ctx)).names == ["glossary"]
    tools.call.assert_not_called()
    registry.unregister("glossary")
    assert asyncio.run(registry.run(ctx)).names == ["lookup_project_knowledge"]


def test_engine_passes_dynamic_content_without_claiming_project_evidence(monkeypatch):
    async def complete(config, client, prompt, stream):
        assert "没有项目资料" in prompt[0]["content"]
        assert "内置词典条目" in prompt[-1]["content"]
        stream.body = "术语解释"
        return {}

    monkeypatch.setattr(copilot_v2_engine, "_complete", complete)
    default_registry.register(Glossary())
    try:
        result = asyncio.run(copilot_v2_engine.generate_card(
            config=LlmConfig("https://relay.example", "", "test"), job_id="j", segments=[],
            user_request="解释术语", tools=CopilotTools(None, "m", "general"), on_delta=lambda *_: None,
        ))
        assert result["metrics"]["tool_names"] == ["glossary"]
        assert result["card"]["evidence"] == []
    finally:
        default_registry.unregister("glossary")
