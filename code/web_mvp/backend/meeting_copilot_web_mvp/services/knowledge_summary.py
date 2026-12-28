"""Small, versioned summaries. The foreground path never calls a provider."""

from __future__ import annotations

import json
import re
import sqlite3
import time

_TABLE = """
CREATE TABLE IF NOT EXISTS knowledge_document_summaries(
    document_id TEXT NOT NULL REFERENCES knowledge_documents(id) ON DELETE CASCADE,
    version_id TEXT PRIMARY KEY NOT NULL REFERENCES knowledge_versions(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES knowledge_projects(id) ON DELETE CASCADE,
    summary_text TEXT NOT NULL CHECK(length(summary_text) BETWEEN 1 AND 240),
    key_terms_json TEXT NOT NULL CHECK(json_valid(key_terms_json) AND json_type(key_terms_json)='array'
                                      AND json_array_length(key_terms_json)<=12),
    summary_source TEXT NOT NULL CHECK(summary_source IN ('extractive','llm')),
    content_hash TEXT NOT NULL,
    updated_at_ms INTEGER NOT NULL
)
"""
_WRITE = """
INSERT INTO knowledge_document_summaries(
    document_id,version_id,project_id,summary_text,key_terms_json,summary_source,content_hash,updated_at_ms
) VALUES (?,?,?,?,?,'extractive',?,?)
ON CONFLICT(version_id) DO UPDATE SET summary_text=excluded.summary_text,
    key_terms_json=excluded.key_terms_json,summary_source='extractive',content_hash=excluded.content_hash,
    updated_at_ms=excluded.updated_at_ms,project_id=excluded.project_id,document_id=excluded.document_id
"""
_SIGNALS = re.compile(r"决定|决策|确认|结论|截止|完成|发布|优先|上线|负责|计划|风险|必须|禁止|预算|[\dA-Za-z]")
_ENTITIES = re.compile(
    r"[A-Za-z][A-Za-z0-9_.+-]{1,31}|\d+(?:[./-]\d+)*(?:万元|亿元|[%万亿元天日月年])?"
    r"|[\u3400-\u9fff]{2,6}(?=负责|跟进|确认|项目|方案)"
    r"|周[一二三四五六日天](?:上午|下午|晚上)?(?:[零一二两三四五六七八九十\d]+点)?"
)
_PHRASES = re.compile(r"[\u3400-\u9fff]{2,8}")


def install_summary_schema(connection: sqlite3.Connection) -> None:
    """Add an optional extension to v26 without changing older clients' migration fingerprints."""
    connection.execute(_TABLE)
    connection.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_summaries_project "
                       "ON knowledge_document_summaries(project_id,updated_at_ms DESC)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_documents_project_meeting "
                       "ON knowledge_documents(project_id,source_meeting_id,updated_at_ms DESC)")
    # Also cover versions added by an older client since the previous launch.
    missing = connection.execute(
        "SELECT v.id FROM knowledge_documents d JOIN knowledge_versions v ON v.id=COALESCE("
        "d.active_version_id,(SELECT id FROM knowledge_versions WHERE document_id=d.id ORDER BY number DESC LIMIT 1)) "
        "LEFT JOIN knowledge_document_summaries s ON s.version_id=v.id AND s.content_hash=v.content_hash "
        "WHERE d.status!='deleted' AND s.version_id IS NULL"
    ).fetchall()
    for (version_id,) in missing:
        ensure_summary(connection, version_id)


def _key_terms(text: str) -> list[str]:
    terms: list[str] = []
    for pattern in (_ENTITIES, _PHRASES):
        for match in pattern.finditer(text):
            term = match.group().rstrip(".")
            if term.startswith("由") and len(term) > 2:
                term = term[1:]
            if term and term not in terms:
                terms.append(term)
                if len(terms) >= 12:
                    return terms
    return terms


def _sentences(content: str):
    seen = set()
    for part in re.split(r"[\r\n。！？；]+", content):
        sentence = " ".join(part.strip(" \t#*>-•").split())
        if not sentence or sentence in seen:
            continue
        seen.add(sentence)
        score = len(_SIGNALS.findall(sentence[:180])) + (3 if part.lstrip().startswith("#") else 0)
        yield sentence[:180], score


def extractive_summary(title: str, content: str) -> dict:
    """Sample a bounded prefix and closing notes, keeping selected sentences in source order."""
    sample = content if len(content) <= 6144 else content[:5120] + "\n" + content[-1024:]
    sentences = list(_sentences(sample))
    headline = " ".join(title.split())[:52]
    parts = [headline] if headline else []
    remaining = 220 - len(headline)
    if sentences:
        ranking = sorted(range(1, len(sentences)), key=lambda i: -sentences[i][1])
        selected = []
        for i in [0, *ranking]:
            phrase = sentences[i][0]
            if remaining < 5:
                break
            if phrase == headline:
                continue
            fragment = phrase[:min(80 if i == 0 and ranking else 120, remaining - 1)]
            selected.append((i, fragment))
            remaining -= len(fragment) + 1
        parts.extend(fragment for _, fragment in sorted(selected))
    text = "。".join(parts) or "无可提取的正文"
    return {"summary_text": text, "key_terms": _key_terms(text + "\n" + sample), "summary_source": "extractive"}


def ensure_summary(connection: sqlite3.Connection, version_id: str) -> dict:
    """Return the exact version's current summary, rebuilding only when its hash has changed."""
    row = connection.execute(
        "SELECT s.document_id,s.project_id,s.summary_text,s.key_terms_json,s.summary_source,s.content_hash,s.updated_at_ms "
        "FROM knowledge_document_summaries s JOIN knowledge_versions v ON v.id=s.version_id "
        "JOIN knowledge_documents d ON d.id=v.document_id WHERE v.id=? AND s.content_hash=v.content_hash "
        "AND s.document_id=d.id AND s.project_id=d.project_id", (version_id,)
    ).fetchone()
    if row is not None:
        doc, project, text, terms, source, digest, updated = row
        return dict(document_id=doc, project_id=project, version_id=version_id, content_hash=digest,
                    updated_at_ms=updated, summary_text=text, key_terms=json.loads(terms), summary_source=source)
    return refresh_summary(connection, version_id)


def refresh_summary(connection: sqlite3.Connection, version_id: str) -> dict:
    row = connection.execute(
        "SELECT d.id,d.project_id,d.title,v.content_hash,substr(v.content,1,6144),"
        "CASE WHEN length(v.content)>6144 THEN substr(v.content,-1024) END "
        "FROM knowledge_versions v JOIN knowledge_documents d ON d.id=v.document_id WHERE v.id=?", (version_id,)
    ).fetchone()
    if row is None:
        raise KeyError("knowledge version not found")
    document, project, title, digest, prefix, suffix = row
    summary = extractive_summary(title, prefix + (suffix or ""))
    updated = time.time_ns() // 1_000_000
    connection.execute(_WRITE, (document, version_id, project, summary["summary_text"],
                                 json.dumps(summary["key_terms"], ensure_ascii=False), digest, updated))
    return dict(document_id=document, version_id=version_id, project_id=project,
                content_hash=digest, updated_at_ms=updated, **summary)


def configure_summary(app, repository, *, context=None) -> None:
    if repository is not None:
        from .knowledge_summary_worker import SummaryQueue

        repository.summary_queue = SummaryQueue(repository, context=context)
        if app is not None:
            app.state.knowledge_summary_queue = repository.summary_queue


def schedule_summary(repository, version_id: str) -> bool:
    queue = getattr(repository, "summary_queue", None)
    return queue is not None and queue.submit(version_id)


def stop_summaries(repository) -> None:
    queue = getattr(repository, "summary_queue", None)
    if queue is not None:
        queue.close()
