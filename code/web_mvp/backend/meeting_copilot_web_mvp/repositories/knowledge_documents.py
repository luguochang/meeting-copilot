"""Document versions, active projections and FTS indexing on the parent repository transaction."""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath
import re
import time
from typing import Any, Mapping, Sequence
import uuid

from ..services.knowledge_summary import ensure_summary, refresh_summary, schedule_summary


MAX_CONTENT_CHARACTERS = 2_000_000
MAX_SPANS = 5_000
MAX_SPAN_CHARACTERS = 4_000
_UNSET = object()
_KINDS = frozenset({"upload", "note", "meeting_document"})
_ORIGINS = frozenset({"extracted", "user", "ai", "meeting_user_final"})


class KnowledgeConflict(RuntimeError):
    """The user or a job edited an object after the caller read it."""


class KnowledgeScopeError(ValueError):
    """A source is outside the explicitly selected project or no longer valid."""


def _now(value: int | None = None) -> int:
    return max(0, int(value)) if value is not None else time.time_ns() // 1_000_000


def _label(value: Any, field: str, maximum: int = 200) -> str:
    if not isinstance(value, str) or not (value := value.strip()) or len(value) > maximum:
        raise ValueError(f"{field} must contain 1 to {maximum} characters")
    if any(ord(character) < 32 for character in value):
        raise ValueError(f"{field} contains control characters")
    return value


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _tokens(value: str, *, query: bool = False) -> list[str]:
    """Space-delimited Unicode grams let FTS5 match one/two-character Chinese terms."""
    result: list[str] = []
    seen: set[str] = set()
    for item in re.findall(r"[\u3400-\u9fff]+|[A-Za-z0-9_]+", value.casefold()):
        if re.fullmatch(r"[\u3400-\u9fff]+", item):
            parts = ([item] if len(item) == 1 else [item[index:index + 2] for index in range(len(item) - 1)])
            if not query:
                parts = [*item, *parts]
        else:
            parts = [item]
        for part in parts:
            if part not in seen:
                result.append(part)
                seen.add(part)
    return result


def content_spans(content: str) -> list[dict[str, Any]]:
    """Locators describe the corrected text, never invent original PDF page numbers."""
    spans: list[dict[str, Any]] = []
    for paragraph, block in enumerate(re.split(r"\n\s*\n", content), 1):
        block = block.strip()
        for offset in range(0, len(block), MAX_SPAN_CHARACTERS):
            spans.append({"text": block[offset:offset + MAX_SPAN_CHARACTERS],
                          "locator": {"type": "converted_text", "paragraph": paragraph, "offset": offset}})
    return spans


class KnowledgeDocumentsMixin:
    def _document_source(self, document: dict[str, Any]) -> dict[str, Any]:
        from ..source_library_provenance import library_source_status

        binding = self._conn.execute("SELECT source_kind,source_id FROM knowledge_source_bindings WHERE document_id=?",
                                     (document["id"],)).fetchone()
        latest = self._conn.execute("SELECT id FROM knowledge_versions WHERE document_id=? ORDER BY number DESC LIMIT 1",
                                    (document["id"],)).fetchone()
        selected = document["active_version_id"] or (latest[0] if latest is not None else None)
        status = library_source_status(self._conn, document["id"], selected)
        if selected and status == "current" and document["status"] != "deleted":
            summary = ensure_summary(self._conn, selected)
            document.update(summary=summary, summary_text=summary["summary_text"],
                            key_terms=summary["key_terms"], summary_source=summary["summary_source"])
        return {**document, "source_status": status,
                "source_binding": dict(binding) if binding is not None else None}

    def create_document(self, project_id: str, title: str, *, folder_id: str | None = None, kind: str = "upload",
                        source_meeting_id: str | None = None, filename: str | None = None,
                        content_type: str | None = None, file_size_bytes: int = 0, original_sha256: str | None = None,
                        original_relative_path: str | None = None, now_ms: int | None = None) -> dict[str, Any]:
        title = _label(title, "title")
        if kind not in _KINDS:
            raise ValueError("unsupported document kind")
        if filename is not None and (not isinstance(filename, str) or len(filename) > 240 or not filename.strip()
                                     or any(character in filename for character in ("/", "\\", ":", "\x00"))
                                     or any(ord(character) < 32 for character in filename)
                                     or filename in {".", ".."}):
            raise ValueError("unsafe document filename")
        if original_relative_path is not None:
            path = PurePosixPath(original_relative_path)
            if (path.is_absolute() or ".." in path.parts or "\\" in original_relative_path or ":" in original_relative_path
                    or not path.parts or path.parts[0] != "knowledge_assets"):
                raise ValueError("unsafe original document path")
        if not 0 <= int(file_size_bytes) <= 20 * 1024 * 1024:
            raise ValueError("document file exceeds 20 MiB")
        if content_type is not None and (not isinstance(content_type, str) or len(content_type) > 200
                                        or any(ord(character) < 32 for character in content_type)):
            raise ValueError("invalid document content type")
        if original_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", original_sha256):
            raise ValueError("invalid original SHA256")
        document_id, timestamp = _id("document"), _now(now_ms)
        with self._write():
            self._project(project_id)
            self._folder(folder_id, project_id)
            if source_meeting_id is not None and self._conn.execute("SELECT 1 FROM meetings WHERE id=?", (source_meeting_id,)).fetchone() is None:
                raise KeyError("source meeting not found")
            self._conn.execute("INSERT INTO knowledge_documents(id,project_id,folder_id,kind,title,source_meeting_id,filename,"
                               "content_type,file_size_bytes,original_sha256,original_relative_path,created_at_ms,updated_at_ms) "
                               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (document_id, project_id, folder_id, kind, title, source_meeting_id,
                               filename, content_type, int(file_size_bytes), original_sha256, original_relative_path, timestamp, timestamp))
            return self._get("knowledge_documents", document_id)

    def get_document(self, document_id: str) -> dict[str, Any]:
        with self._lock:
            return self._get("knowledge_documents", document_id)

    def list_documents(self, project_id: str, *, folder_id: str | None = None, status: str = "all",
                       query: str = "", limit: int = 100, cursor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._project(project_id, active=False)
            clauses, parameters = ["project_id=?", "status!='deleted'"], [project_id]
            if status not in {"all", "draft", "active", "disabled", "deleted"}:
                raise ValueError("invalid document status")
            if status == "deleted":
                clauses.remove("status!='deleted'")
            if status != "all":
                clauses.append("status=?")
                parameters.append(status)
            if folder_id is not None:
                ids = self._folder_ids(project_id, folder_id)
                clauses.append("folder_id IN (" + ",".join("?" for _ in ids) + ")")
                parameters.extend(ids)
            if query.strip():
                clauses.append("instr(lower(title),lower(?))>0")
                parameters.append(query.strip()[:200])
            page = self._page("knowledge_documents", clauses=clauses, parameters=parameters, limit=limit, cursor=cursor)
            page["items"] = [self._document_source(item) for item in page["items"]]
            return page

    def set_import_status(self, document_id: str, status: str, *, error_code: str | None = None,
                          now_ms: int | None = None) -> dict[str, Any]:
        if status not in {"pending", "extracted", "needs_ocr", "unavailable", "failed"}:
            raise ValueError("invalid import status")
        with self._write():
            current = self._get("knowledge_documents", document_id)
            if current["status"] == "deleted":
                raise KnowledgeScopeError("document is deleted")
            self._conn.execute("UPDATE knowledge_documents SET import_status=?,error_code=?,updated_at_ms=? WHERE id=?",
                               (status, error_code, _now(now_ms), document_id))
            return self._get("knowledge_documents", document_id)

    def add_version(self, document_id: str, content: str, *, spans: Sequence[Mapping[str, Any]] | None = None,
                    origin: str = "user", expected_revision: int | None = None, base_version_id: str | None = None,
                    now_ms: int | None = None) -> dict[str, Any]:
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_CONTENT_CHARACTERS:
            raise ValueError("document content is empty or exceeds the character limit")
        if origin not in _ORIGINS:
            raise ValueError("unsupported version origin")
        normalized_spans = content_spans(content) if spans is None else list(spans)
        if not normalized_spans or len(normalized_spans) > MAX_SPANS:
            raise ValueError("document spans are empty or exceed the limit")
        for span in normalized_spans:
            if (not isinstance(span, Mapping) or not isinstance(span.get("text"), str) or not span["text"].strip()
                    or len(span["text"]) > MAX_SPAN_CHARACTERS or span["text"] not in content
                    or not isinstance(span.get("locator"), Mapping)
                    or len(json.dumps(dict(span["locator"]), ensure_ascii=False)) > 2_000):
                raise ValueError("invalid source span")
        version_id, timestamp = _id("version"), _now(now_ms)
        with self._write():
            document = self._get("knowledge_documents", document_id)
            self._project(document["project_id"])
            self._expected(document, expected_revision)
            if document["status"] == "deleted":
                raise KnowledgeScopeError("document is deleted")
            base = base_version_id or document["active_version_id"]
            if base is None:
                previous = self._conn.execute("SELECT id FROM knowledge_versions WHERE document_id=? ORDER BY number DESC LIMIT 1", (document_id,)).fetchone()
                base = previous[0] if previous is not None else None
            if base is not None and self._get("knowledge_versions", base)["document_id"] != document_id:
                raise KnowledgeScopeError("base version belongs to another document")
            number = self._conn.execute("SELECT COALESCE(MAX(number),0)+1 FROM knowledge_versions WHERE document_id=?", (document_id,)).fetchone()[0]
            self._conn.execute("INSERT INTO knowledge_versions(id,document_id,number,content,content_hash,origin,created_at_ms) "
                               "VALUES(?,?,?,?,?,?,?)", (version_id, document_id, number, content,
                               hashlib.sha256(content.encode("utf-8")).hexdigest(), origin, timestamp))
            self._conn.executemany("INSERT INTO knowledge_spans(id,version_id,ordinal,text,locator_json) VALUES(?,?,?,?,?)",
                                   [(_id("span"), version_id, index, span["text"], json.dumps(dict(span["locator"]), ensure_ascii=False))
                                    for index, span in enumerate(normalized_spans)])
            self._conn.execute("UPDATE knowledge_documents SET revision=revision+1,updated_at_ms=? WHERE id=?", (timestamp, document_id))
            from ..source_library_provenance import inherit_library_source

            inherit_library_source(self._conn, document_id, version_id, base)
            ensure_summary(self._conn, version_id)
            return self._version(version_id)

    def _version(self, version_id: str) -> dict[str, Any]:
        version = self._get("knowledge_versions", version_id)
        rows = self._conn.execute("SELECT * FROM knowledge_spans WHERE version_id=? ORDER BY ordinal", (version_id,)).fetchall()
        version["spans"] = [{**dict(row), "locator": json.loads(row["locator_json"])} for row in rows]
        for span in version["spans"]:
            span.pop("locator_json", None)
        return version

    def get_version(self, document_id: str, version_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            document = self._get("knowledge_documents", document_id)
            selected = version_id or document["active_version_id"]
            if selected is None:
                row = self._conn.execute("SELECT id FROM knowledge_versions WHERE document_id=? ORDER BY number DESC LIMIT 1", (document_id,)).fetchone()
                if row is None:
                    raise KeyError("document has no version")
                selected = row[0]
            version = self._version(selected)
            if version["document_id"] != document_id:
                raise KnowledgeScopeError("version belongs to another document")
            from ..source_library_provenance import library_source_status

            version["source_status"] = library_source_status(self._conn, document_id, selected)
            return version

    def list_versions(self, document_id: str, *, before_number: int | None = None, limit: int = 100) -> dict[str, Any]:
        if not 1 <= int(limit) <= 200:
            raise ValueError("limit must be between 1 and 200")
        with self._lock:
            self._get("knowledge_documents", document_id)
            rows = self._conn.execute("SELECT id,document_id,number,content_hash,origin,confirmed_at_ms,created_at_ms "
                                      "FROM knowledge_versions WHERE document_id=? AND number<? ORDER BY number DESC LIMIT ?",
                                      (document_id, before_number if before_number is not None else 2**63 - 1, int(limit) + 1)).fetchall()
            items = [dict(row) for row in rows[:int(limit)]]
            return {"items": items, "next_before_number": items[-1]["number"] if len(rows) > int(limit) else None}

    def _index(self, document: Mapping[str, Any], version: Mapping[str, Any]) -> None:
        self._conn.execute("DELETE FROM knowledge_search WHERE document_id=?", (document["id"],))
        title = " ".join(_tokens(document["title"]))
        self._conn.executemany("INSERT INTO knowledge_search(document_id,version_id,span_id,title_tokens,body_tokens) VALUES(?,?,?,?,?)",
                               [(document["id"], version["id"], span["id"], title, " ".join(_tokens(span["text"])))
                                for span in version["spans"]])

    def confirm_version(self, document_id: str, version_id: str, *, expected_revision: int,
                        now_ms: int | None = None) -> dict[str, Any]:
        timestamp = _now(now_ms)
        with self._write():
            document = self._get("knowledge_documents", document_id)
            self._expected(document, expected_revision)
            self._project(document["project_id"])
            if document["status"] in {"disabled", "deleted"}:
                raise KnowledgeScopeError("document is disabled or deleted")
            version = self._version(version_id)
            if version["document_id"] != document_id:
                raise KnowledgeScopeError("version belongs to another document")
            from ..source_library_provenance import library_source_is_current

            if not library_source_is_current(self._conn, document_id, version_id):
                raise KnowledgeScopeError("document source has changed and needs review")
            self._conn.execute("UPDATE knowledge_versions SET confirmed_at_ms=COALESCE(confirmed_at_ms,?) WHERE id=?", (timestamp, version_id))
            self._conn.execute("UPDATE knowledge_documents SET active_version_id=?,status='active',revision=revision+1,updated_at_ms=? WHERE id=?",
                               (version_id, timestamp, document_id))
            self._index(document, version)
            self._touch(document["project_id"], timestamp)
            memory_queue = getattr(self, "_memory_reconcile_queue", None)
            if memory_queue is not None:
                memory_queue.enqueue(document_id, expected_version_id=version_id, automatic=True)
            confirmed = self._get("knowledge_documents", document_id)
        # An outer archive transaction owns its own post-commit opt-in.
        with self._lock:
            if not self._conn.in_transaction:
                schedule_summary(self, version_id)
        return confirmed

    def update_document(self, document_id: str, *, title: Any = _UNSET, folder_id: Any = _UNSET,
                        status: Any = _UNSET, expected_revision: int | None = None,
                        now_ms: int | None = None) -> dict[str, Any]:
        timestamp = _now(now_ms)
        with self._write():
            current = self._get("knowledge_documents", document_id)
            self._project(current["project_id"])
            self._expected(current, expected_revision)
            if current["status"] == "deleted":
                raise KnowledgeScopeError("deleted document cannot be restored implicitly")
            next_title = current["title"] if title is _UNSET else _label(title, "title")
            folder = current["folder_id"] if folder_id is _UNSET else folder_id
            self._folder(folder, current["project_id"])
            next_status = current["status"] if status is _UNSET else status
            if next_status not in {"draft", "active", "disabled", "deleted"}:
                raise ValueError("invalid document status")
            if next_status == "active" and (current["active_version_id"] is None
                                           or self._version(current["active_version_id"])["confirmed_at_ms"] is None):
                raise KnowledgeScopeError("document has no confirmed version")
            self._conn.execute("UPDATE knowledge_documents SET title=?,folder_id=?,status=?,revision=revision+1,updated_at_ms=? WHERE id=?",
                               (next_title, folder, next_status, timestamp, document_id))
            if next_title != current["title"] and next_status != "deleted" and current.get("summary"):
                refresh_summary(self._conn, current["summary"]["version_id"])
            updated = self._get("knowledge_documents", document_id)
            if next_status == "active":
                self._index(updated, self._version(updated["active_version_id"]))
            else:
                self._conn.execute("DELETE FROM knowledge_search WHERE document_id=?", (document_id,))
            self._touch(current["project_id"], timestamp)
            return updated

    def move_document(self, document_id: str, folder_id: str | None, **kwargs: Any) -> dict[str, Any]:
        return self.update_document(document_id, folder_id=folder_id, **kwargs)

    def set_document_status(self, document_id: str, status: str, **kwargs: Any) -> dict[str, Any]:
        return self.update_document(document_id, status=status, **kwargs)
