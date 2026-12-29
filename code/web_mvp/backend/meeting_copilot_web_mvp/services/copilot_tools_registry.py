"""One read-only tool per turn. Only host-bound project results may carry citations."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from threading import Lock
from typing import Protocol

from .copilot_v2_prompt import SHORTCUTS
from .pi_copilot_tools import CopilotTools


@dataclass(frozen=True)
class CopilotToolContext:
    tools: CopilotTools
    request: str | None
    text: str
    query: str

    @classmethod
    def build(cls, tools, segments, request) -> CopilotToolContext:
        text = " ".join(s["text"] for s in segments[-3:])
        manual = bool(request and request not in SHORTCUTS)
        if manual:
            text = f"{request} {text}"
        return cls(tools, request, text, text[:200] if manual else text[-200:])


class CopilotTool(Protocol):
    """Trusted local implementation. Selection must be cheap and free of I/O."""

    name: str
    description: str

    def should_run(self, ctx: CopilotToolContext) -> bool: ...
    def execute(self, ctx: CopilotToolContext) -> list[dict]: ...


class ProjectBriefing:
    name = "get_project_briefing"
    description = "读取当前完整项目的上次会议简报与遗留事项"

    def should_run(self, ctx: CopilotToolContext) -> bool:
        if not ctx.tools.has_scope or not ctx.text.strip():
            return False
        scope = ctx.tools.scope
        return bool(
            re.search(r"项目简报|上次会议概览|上次遗留", ctx.request or ctx.text)
            and scope["selection_mode"] == "project" and not scope.get("folder_id")
        )

    def execute(self, ctx: CopilotToolContext) -> list[dict]:
        return ctx.tools.call(self.name, {})


class ProjectKnowledge:
    name = "lookup_project_knowledge"
    description = "在本场授权范围内用 SQLite FTS5 查找项目资料"

    def should_run(self, ctx: CopilotToolContext) -> bool:
        return ctx.tools.has_scope and bool(ctx.text.strip())

    def execute(self, ctx: CopilotToolContext) -> list[dict]:
        return ctx.tools.call(self.name, {"query": ctx.query})


@dataclass(frozen=True)
class ToolResult:
    names: list[str] = field(default_factory=list)
    knowledge: list[dict] = field(default_factory=list)
    supplement: list[dict] = field(default_factory=list)


class CopilotToolRegistry:
    """Publish immutable snapshots. A turn executes the first matching tool only."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._tools: tuple[CopilotTool, ...] = (ProjectBriefing(), ProjectKnowledge())

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(tool.name for tool in self._tools)

    def register(self, tool: CopilotTool) -> None:
        """Let a specialized tool match before general project search."""
        with self._lock:
            if not tool.name.strip() or tool.name in self.names:
                raise ValueError("copilot tool name is empty or already registered")
            self._tools = (tool, *self._tools)

    def unregister(self, name: str) -> None:
        with self._lock:
            self._tools = tuple(tool for tool in self._tools if tool.name != name)

    async def run(self, ctx: CopilotToolContext) -> ToolResult:
        for tool in self._tools:
            if tool.should_run(ctx):
                rows = await asyncio.to_thread(tool.execute, ctx)
                if isinstance(tool, (ProjectBriefing, ProjectKnowledge)):
                    return ToolResult([tool.name], knowledge=rows)
                return ToolResult([tool.name], supplement=rows)
        return ToolResult()


default_registry = CopilotToolRegistry()
