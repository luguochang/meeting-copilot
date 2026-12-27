from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException


class EntitiesMixin:
    def _set_v2_entity_status(
        self,
        meeting_id: str,
        entity_id: str,
        status: str,
    ) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        if status == "ignore":
            status = "dismissed"
        try:
            entity = persistence.set_entity_status(
                meeting_id=meeting_id,
                entity_id=entity_id,
                status=status,
                now_ms=time.time_ns() // 1_000_000,
                correlation_id=meeting_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"entity": entity}

    def confirm_v2_entity(self, meeting_id: str, entity_id: str) -> dict[str, Any]:
        return self._set_v2_entity_status(meeting_id, entity_id, "confirmed")

    def dismiss_v2_entity(self, meeting_id: str, entity_id: str) -> dict[str, Any]:
        return self._set_v2_entity_status(meeting_id, entity_id, "dismissed")

    def ignore_v2_entity(self, meeting_id: str, entity_id: str) -> dict[str, Any]:
        return self._set_v2_entity_status(meeting_id, entity_id, "dismissed")

    def update_v2_entity_status(
        self,
        meeting_id: str,
        entity_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        editable_fields = {
            field: payload[field] for field in ("text", "owner", "deadline", "mitigation") if field in payload
        }
        if editable_fields:
            try:
                entity = self._require_v2_persistence().update_entity_fields(
                    meeting_id=meeting_id,
                    entity_id=entity_id,
                    fields=editable_fields,
                    expected_version=(
                        int(payload["expected_version"]) if payload.get("expected_version") is not None else None
                    ),
                    now_ms=time.time_ns() // 1_000_000,
                    correlation_id=meeting_id,
                )
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return {"entity": entity}
        return self._set_v2_entity_status(
            meeting_id,
            entity_id,
            str(payload.get("status") or payload.get("action") or "").strip().lower(),
        )

    def merge_v2_entities(
        self,
        meeting_id: str,
        target_entity_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        try:
            return self._require_v2_persistence().merge_entities(
                meeting_id=meeting_id,
                target_entity_id=target_entity_id,
                source_entity_id=str(payload.get("source_entity_id") or ""),
                expected_target_version=(
                    int(payload["expected_target_version"])
                    if payload.get("expected_target_version") is not None
                    else None
                ),
                expected_source_version=(
                    int(payload["expected_source_version"])
                    if payload.get("expected_source_version") is not None
                    else None
                ),
                now_ms=time.time_ns() // 1_000_000,
                correlation_id=meeting_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def register_entities(self, router: APIRouter) -> None:
        router.post("/v2/meetings/{meeting_id}/entities/{entity_id}/confirm")(self.confirm_v2_entity)
        router.post("/v2/meetings/{meeting_id}/entities/{entity_id}/dismiss")(self.dismiss_v2_entity)
        router.post("/v2/meetings/{meeting_id}/entities/{entity_id}/ignore")(self.ignore_v2_entity)
        router.patch("/v2/meetings/{meeting_id}/entities/{entity_id}")(self.update_v2_entity_status)
        router.post("/v2/meetings/{meeting_id}/entities/{target_entity_id}/merge")(self.merge_v2_entities)
