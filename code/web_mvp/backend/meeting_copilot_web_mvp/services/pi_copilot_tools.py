"""Per-turn, read-only project lookups. Short handles never become trusted source IDs."""

from __future__ import annotations

import json
from collections.abc import Mapping

from ..knowledge_context import retrieve_meeting_knowledge, source_evidence_state
from .knowledge_closure import briefing

COPILOT_TOOLS = frozenset({"lookup_project_knowledge", "get_project_briefing"})


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def _brief(data):
    latest = data["latest_meeting"]
    summary = None if not latest else {
        "title": latest["title"][:80],
        "summary_text": (latest.get("summary_text") or "")[:320],
    }
    snapshot = {"latest_meeting": summary, "confirmed_decisions": [], "open_action_items": []}
    for i in range(3):
        for key in ("confirmed_decisions", "open_action_items"):
            if i >= len(data[key]):
                continue
            row = data[key][i]
            snapshot[key].append({name: str(row[name])[:120] for name in ("text", "owner", "due") if row.get(name)})
            if _size([snapshot]) > 1200:
                snapshot[key].pop()
    return [snapshot]


def _ref(value):
    if isinstance(value, Mapping):
        value = value.get("ref") or value.get("source_id") or value.get("segment_id")
    return value.strip().strip("[]【】 ") if isinstance(value, str) else ""


class CopilotTools:
    """Keep original citations in the host, exposing only selected snippets to the model."""

    def __init__(self, library, meeting_id, memory_scene, on_lookup=None):
        self.library = library
        self.meeting_id = meeting_id
        self.memory_scene = memory_scene
        self.on_lookup = on_lookup
        self.sources = {}
        self.scope = library.get_meeting_context(meeting_id) if library is not None else None

    @property
    def has_scope(self):
        return bool(self.scope and self.scope["project_id"] and (
            self.scope["selection_mode"] == "project" or self.scope["selected_document_ids"]
        ))

    def call(self, name, arguments):
        if name == "lookup_project_knowledge":
            query = arguments.get("query")
            if set(arguments) != {"query"} or not isinstance(query, str) or not query.strip():
                raise ValueError("expected a project search query")
        elif name != "get_project_briefing" or arguments:
            raise ValueError("model cannot supply a project scope")
        if self.on_lookup:
            self.on_lookup()
        if not self.has_scope:
            return []
        with self.library._lock:
            if self.library.get_meeting_context(self.meeting_id) != self.scope:
                return []
            if name == "lookup_project_knowledge":
                return self._lookup(query.strip()[:200])
            # A project-wide briefing would bypass a folder or explicit document selection.
            if self.scope["selection_mode"] != "project" or self.scope.get("folder_id"):
                return []
            data = briefing(self.library, self.scope["project_id"], exclude_meeting_id=self.meeting_id)
            return _brief(data) if self.library.get_meeting_context(self.meeting_id) == self.scope else []

    def _lookup(self, query):
        rows = retrieve_meeting_knowledge(self.library, self.meeting_id, query, memory_scene=self.memory_scene)
        result = []
        for item in rows[:3]:
            if (item["project_id"], item["context_revision"]) != (self.scope["project_id"], self.scope["context_revision"]):
                return []
            ref = f"K{len(self.sources) + 1}"
            row = {"ref": ref, "title": item["title"][:60], "text": item["quote"][:310]}
            while row["text"] and _size([*result, row]) > 1200:
                row["text"] = row["text"][:-20]
            if row["text"].strip():
                self.sources[ref] = {**item, "quote": row["text"]}
                result.append(row)
        return result

    def _current_sources(self, refs):
        matches = [source for ref, source in self.sources.items() if ref in refs]
        if not matches:
            return []
        with self.library._lock:
            return [row for row in matches
                    if source_evidence_state(self.library._conn, self.meeting_id, [row]) == "valid"]

    def bind(self, response, context):
        """Resolve only host-supplied IDs. An invalid reference doesn't invalidate useful prose."""
        card = response.get("intervention")
        if not isinstance(card, Mapping):
            return
        raw = card.get("evidence_refs") or []
        refs = {_ref(value) for value in (raw[:8] if isinstance(raw, list) else [raw])}
        segments = [row["id"] for field in ("context_paragraphs", "new_paragraphs")
                    for row in context.get(field, []) if row.get("id") and row["id"] in refs]
        sources = self._current_sources(refs)
        response["host_source_evidence"] = sources
        response["intervention"] = {
            **card, "document_evidence_refs": [], "source_evidence": sources,
            "evidence_segment_ids": list(dict.fromkeys(segments)),
            "grounding_mode": "grounded" if sources or segments else "reference",
        }
