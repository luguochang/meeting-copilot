from __future__ import annotations

import time
import uuid
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field


class StandaloneNoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    body: str = ""
    meeting_id: None = None
    source_kind: Literal["manual"] = "manual"
    source_message_id: None = None
    evidence: list[Any] = Field(default_factory=list, max_length=0)


class NotesMixin:
    def get_v2_notes(
        self,
        meeting_id: str | None = None,
        status: str = "active",
        query: str = "",
        before_updated_at_ms: int | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        try:
            return self._require_v2_persistence().list_notes(
                meeting_id=meeting_id,
                status=status,
                query=query,
                before_updated_at_ms=before_updated_at_ms,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def post_standalone_note(self, payload: StandaloneNoteInput) -> dict[str, Any]:
        try:
            note = self._require_v2_persistence().create_standalone_note(
                title=payload.title, body=payload.body, now_ms=time.time_ns() // 1_000_000,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"note": note}

    def post_v2_note(self, meeting_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            note = self._require_v2_persistence().create_note(
                note_id=f"note_{uuid.uuid4().hex}",
                meeting_id=meeting_id,
                title=str(payload.get("title") or ""),
                body=str(payload.get("body") or ""),
                source_kind=str(payload.get("source_kind") or "manual"),
                source_message_id=payload.get("source_message_id"),
                evidence=payload.get("evidence") or [],
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"note": note}

    def get_v2_note(self, note_id: str) -> dict[str, Any]:
        try:
            return {"note": self._require_v2_persistence().get_note(note_id)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    def patch_v2_note(self, note_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            note = self._require_v2_persistence().update_note(
                note_id,
                expected_version=payload.get("expected_version"),
                title=payload.get("title"),
                body=payload.get("body"),
                status=payload.get("status"),
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            status_code = 409 if "version conflict" in str(exc) else 422
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        return {"note": note}

    def delete_v2_note(self, note_id: str, expected_version: int = Query(..., ge=1)) -> dict[str, Any]:
        try:
            note = self._require_v2_persistence().update_note(
                note_id,
                expected_version=expected_version,
                status="deleted",
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            status_code = 409 if "version conflict" in str(exc) else 422
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        return {"note": note}

    def post_v2_note_evidence(self, note_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            note = self._require_v2_persistence().add_note_evidence(
                note_id,
                payload.get("evidence") or [],
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"note": note}

    def delete_v2_note_evidence(self, note_id: str, ordinal: int) -> dict[str, Any]:
        try:
            note = self._require_v2_persistence().delete_note_evidence(
                note_id,
                ordinal,
                now_ms=time.time_ns() // 1_000_000,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"note": note}

    def post_v2_user_entity(self, meeting_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        kind = str(payload.get("kind") or "").strip()
        source_message_id = str(payload.get("source_message_id") or "").strip()
        if source_message_id:
            entity_id = f"user_{kind}_{uuid.uuid5(uuid.NAMESPACE_URL, f'{meeting_id}:{source_message_id}:{kind}').hex}"
        else:
            entity_id = f"user_{kind}_{uuid.uuid4().hex}"
        try:
            entity = self._require_v2_persistence().create_user_entity(
                meeting_id=meeting_id,
                entity_id=entity_id,
                kind=kind,
                text=str(payload.get("text") or ""),
                evidence=payload.get("evidence") or [],
                now_ms=time.time_ns() // 1_000_000,
                source_evidence=payload.get("source_evidence"),
                source_message_id=source_message_id or None,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"entity": entity}

    def register_notes(self, router: APIRouter) -> None:
        router.get("/v2/notes")(self.get_v2_notes)
        router.post("/v2/notes", status_code=201)(self.post_standalone_note)
        router.post("/v2/meetings/{meeting_id}/notes", status_code=201)(self.post_v2_note)
        router.get("/v2/notes/{note_id}")(self.get_v2_note)
        router.patch("/v2/notes/{note_id}")(self.patch_v2_note)
        router.delete("/v2/notes/{note_id}")(self.delete_v2_note)
        router.post("/v2/notes/{note_id}/evidence")(self.post_v2_note_evidence)
        router.delete("/v2/notes/{note_id}/evidence/{ordinal}")(self.delete_v2_note_evidence)
        router.post("/v2/meetings/{meeting_id}/entities", status_code=201)(self.post_v2_user_entity)
