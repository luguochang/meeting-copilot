"""Bounded local sources shared by answer lanes; no provider calls or global search."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Mapping, Sequence

from .knowledge_repository import KnowledgeRepository, KnowledgeScopeError
from .services.knowledge_retrieval import meeting_scope, project_evidence, project_source_current


MAX_KNOWLEDGE_SOURCES = 6
MAX_KNOWLEDGE_CHARACTERS = 3_600
MAX_QUOTE_CHARACTERS = 900
MAX_COMPLETE_MATERIAL_SOURCES = 12
MAX_COMPLETE_MATERIAL_CHARACTERS = 8_000
_QUESTION_WORDS = re.compile(r"(?:请问|帮我|能不能|是否|为什么|怎么样|怎么|什么|多少|哪些|哪个|何时|时候|目前|现在|一下|是多少|是什么)")


def knowledge_query(question: str) -> str:
    return _QUESTION_WORDS.sub(" ", question).strip()[:200] or question.strip()[:200]


def _attachment_evidence(repository, meeting_id, query, prefer_complete):
    from .meeting_materials import MeetingMaterialsRepository

    materials = MeetingMaterialsRepository(repository)
    if prefer_complete:
        items = materials.preview_background(
            meeting_id, max_characters=MAX_COMPLETE_MATERIAL_CHARACTERS,
            limit=MAX_COMPLETE_MATERIAL_SOURCES, max_files=6, max_quote_characters=None,
        )
        if items:
            return items, True
    items = materials.search_for_meeting(meeting_id, query, limit=MAX_KNOWLEDGE_SOURCES) if query else []
    return items or materials.preview_background(meeting_id), False


def _bounded_sources(context, project_items, material_items, complete_materials):
    if complete_materials:
        # Reserve selected attachments first so a promised full read is never partial.
        items = material_items + project_items
    else:
        groups = (material_items, project_items)
        items = [group[i] for i in range(max(map(len, groups))) for group in groups if i < len(group)]
    remaining = MAX_COMPLETE_MATERIAL_CHARACTERS if complete_materials else MAX_KNOWLEDGE_CHARACTERS
    source_limit = MAX_COMPLETE_MATERIAL_SOURCES if complete_materials else MAX_KNOWLEDGE_SOURCES
    result = []
    for item in items[:source_limit]:
        material = item["source_type"] == "meeting_attachment"
        whole = material and complete_materials
        quote = item["quote"][:remaining] if whole else item["quote"][:min(MAX_QUOTE_CHARACTERS, remaining)].strip()
        if not quote.strip():
            break
        keys = ("source_type", "source_id", "title", "version_id", "version", "content_hash", "locator")
        keys += (("set_id", "meeting_id", "attachment_id", "context_revision") if material else
                 ("document_id", "project_id", "source_meeting_id", "retrieval_mode"))
        evidence = {key: item[key] for key in keys}
        evidence["quote"] = quote
        if not material:
            evidence["context_revision"] = context["context_revision"]
            if "summary_source" in item:
                evidence["summary_source"] = item["summary_source"]
        result.append(evidence)
        remaining -= len(quote)
    return result


def retrieve_meeting_knowledge(repository: KnowledgeRepository, meeting_id: str, question: str, *,
                               memory_scene: str = "general", include_attachments: bool = False,
                               prefer_complete_attachments: bool = False,
                               include_fallback: bool = True) -> list[dict[str, Any]]:
    """Ask AI uses scoped summaries. Verbatim-only tools deliberately opt out of derived content."""
    from .meeting_materials import material_input_context

    query = knowledge_query(question)
    if not query and not (include_attachments and prefer_complete_attachments):
        return []
    context = repository.get_meeting_context(meeting_id)
    try:
        project_items = project_evidence(repository, context, question, query, limit=MAX_KNOWLEDGE_SOURCES,
                                         memory_scene=memory_scene, include_fallback=include_fallback)
    except (KeyError, KnowledgeScopeError):
        project_items = []
    with repository._lock:
        materials_binding = material_input_context(repository._conn, meeting_id) if include_attachments else {}
    material_items, complete_materials = [], False
    if materials_binding:
        try:
            material_items, complete_materials = _attachment_evidence(
                repository, meeting_id, query, prefer_complete_attachments
            )
        except (KeyError, KnowledgeScopeError):
            return []
    result = _bounded_sources(context, project_items, material_items, complete_materials)
    with repository._lock:
        if repository.get_meeting_context(meeting_id)["context_revision"] != context["context_revision"]:
            return []
        if include_attachments and material_input_context(repository._conn, meeting_id) != materials_binding:
            return []
        # Read-time validation and later answer publication share the same source barrier.
        return result if source_evidence_state(repository._conn, meeting_id, result) == "valid" else []


def format_source_evidence(evidence: Sequence[Mapping[str, Any]]) -> str:
    lines = []
    for item in evidence:
        if item.get("source_type") in {"document", "meeting_attachment", "project_state"}:
            locator = json.dumps(item.get("locator") or {}, ensure_ascii=False, separators=(",", ":"))
            label = {"project_state": "项目状态 · ", "document_summary": "资料摘要（非原文） · "}.get(
                item.get("retrieval_mode"), ""
            )
            lines.append(f"[资料:{item['source_id']}] {label}{item['title']} · 版本{item['version']} · {locator}\n{item['quote']}")
        else:
            lines.append(f"[{item['segment_id']} {int(item.get('start_ms') or 0) // 1000}s] {item['quote']}")
    return "\n".join(lines)


def source_evidence_state(connection: sqlite3.Connection, meeting_id: str, evidence: Sequence[Mapping[str, Any]]) -> str:
    """Validate on the caller's SQLite transaction, avoiding cross-repository lock races."""
    unknown = not evidence
    context = None
    for item in evidence:
        if item.get("source_type") == "meeting_attachment":
            from .meeting_materials import attachment_source_state

            if attachment_source_state(connection, meeting_id, item) != "valid":
                return "stale"
        elif item.get("source_type") in {"document", "project_state"} or item.get("retrieval_mode") is not None:
            context = context or meeting_scope(connection, meeting_id)
            if not project_source_current(connection, context, item):
                return "stale"
        else:
            if not item.get("evidence_hash") or item.get("revision") is None:
                unknown = True  # Legacy history has no verifiable version.
                continue
            row = connection.execute(
                "SELECT evidence_hash,revision,normalized_text FROM transcript_segments WHERE meeting_id=? AND segment_id=?",
                (meeting_id, item.get("segment_id")),
            ).fetchone()
            quote = item.get("quote")
            if (row is None or row["evidence_hash"] != item["evidence_hash"] or row["revision"] != item["revision"]
                    or not isinstance(quote, str) or not quote.strip() or quote not in row["normalized_text"]):
                return "stale"
    return "unknown" if unknown else "valid"
