from __future__ import annotations

import hashlib
import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from meeting_copilot_web_mvp import asr_stream
from meeting_copilot_web_mvp.knowledge_repository import KnowledgeConflict, KnowledgeScopeError
from meeting_copilot_web_mvp.meeting_preparation import normalize_correction_mode, normalize_live_analysis_profile
from meeting_copilot_web_mvp.repository import SESSION_ID_PATTERN
from meeting_copilot_web_mvp.storage_governance import UnsafeManagedPathError, preflight_meeting_storage

from ..services.meeting_metadata import _v2_snapshot_with_meeting_metadata, _validated_v2_meeting_title


class MeetingsMixin:
    def put_v2_meeting_preparation(self,
        meeting_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        store = self._require_meeting_preparation_store()
        try:
            with self.live_profile_guard:
                requested_mode = payload.get("correction_mode")
                if "correction_mode" not in payload and store.get(meeting_id) is None:
                    requested_mode = "llm_only"
                if "correction_mode" in payload:
                    if requested_mode is None:
                        raise ValueError("correction_mode must be local_and_llm or llm_only")
                    requested_mode = normalize_correction_mode(requested_mode)
                    if requested_mode != self._meeting_correction_mode(meeting_id) and self._meeting_correction_mode_locked(meeting_id):
                        raise HTTPException(409, detail={"error": "correction_mode_locked",
                            "message": "校对方式只能在采集前修改；请在下一场会议选择。"})
                requested_profile = payload.get("live_analysis_profile")
                if "live_analysis_profile" in payload:
                    if requested_profile is None:
                        raise ValueError("live_analysis_profile must be participation or legacy")
                    requested_profile = normalize_live_analysis_profile(requested_profile)
                    if requested_profile != self._live_analysis_profile(meeting_id) and self._live_analysis_profile_locked(meeting_id):
                        raise HTTPException(409, detail={"error": "live_analysis_profile_locked",
                            "message": "使用方式只能在采集前修改；请在下一场会议选择。"})
                preparation = store.save(
                    meeting_id,
                    hotwords=payload.get("hotwords") or [],
                    input_source=str(payload.get("input_source") or "microphone"),
                    input_device_id=payload.get("input_device_id"),
                    input_device_name=payload.get("input_device_name"),
                    notice_acknowledged=bool(payload.get("notice_acknowledged", False)),
                    preset_id=str(payload.get("preset_id") or "general"),
                    meeting_goal=payload.get("meeting_goal"),
                    participant_role=payload.get("participant_role"),
                    focus_points=payload.get("focus_points") or [],
                    output_format=str(payload.get("output_format") or "standard"),
                    proactive_suggestion_policy=str(
                        payload.get("proactive_suggestion_policy") or "low_frequency"
                    ),
                    live_analysis_profile=requested_profile,
                    correction_mode=requested_mode,
                    updated_at_ms=time.time_ns() // 1_000_000,
                )
            words = list(dict.fromkeys([*preparation.hotwords, *[item["canonical"] for item in self._remembered_terms(meeting_id)]]))
            accepted = []
            for word in words:
                if len(accepted) >= 50 or sum(map(len, accepted)) + len(word) > 2000:
                    break
                accepted.append(word)
            asr_stream.set_session_hotwords(meeting_id, accepted)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return preparation.to_dict()

    def create_v2_meeting(self, payload: dict[str, Any], request: Request) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        request_key = str(request.headers.get("idempotency-key") or "").strip()
        if len(request_key) > 240 or any(ord(character) < 32 for character in request_key):
            raise HTTPException(422, detail="invalid idempotency key")
        creation_key = f"api.meeting.create:{hashlib.sha256(request_key.encode()).hexdigest()}" if request_key else None
        meeting_id = str(payload.get("meeting_id") or (f"meeting_{hashlib.sha256(request_key.encode()).hexdigest()[:32]}" if request_key else f"meeting_{uuid.uuid4().hex}"))
        material_set_id = payload.get("material_set_id")
        expected_revision = payload.get("expected_material_set_revision")
        if material_set_id is not None and (not isinstance(material_set_id, str) or not material_set_id.strip() or len(material_set_id) > 240):
            raise HTTPException(422, detail="invalid material_set_id")
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision < 1):
            raise HTTPException(422, detail="invalid expected_material_set_revision")
        fingerprint = hashlib.sha256(json.dumps({"meeting_id": meeting_id, "title": payload.get("title"), "material_set_id": material_set_id,
            "expected_material_set_revision": expected_revision, "expected_duration_seconds": payload.get("expected_duration_seconds"), "track_count": payload.get("track_count")}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if creation_key:
            try:
                receipt = persistence.get_meeting_creation_receipt(creation_key, fingerprint)
                if receipt is not None:
                    return {key: receipt.get(key) for key in ("meeting", "material_set", "storage_preflight")}
            except RuntimeError as exc:
                raise HTTPException(409, detail=str(exc)) from exc
        if not SESSION_ID_PATTERN.fullmatch(meeting_id):
            raise HTTPException(status_code=422, detail="meeting_id contains unsafe characters")
        try:
            expected_duration_seconds = float(payload.get("expected_duration_seconds") or 3_600)
            if self.data_dir_path is None:
                raise RuntimeError("persistent data directory is unavailable")
            preflight = preflight_meeting_storage(
                data_dir=self.data_dir_path,
                expected_duration_seconds=expected_duration_seconds,
                track_count=max(1, int(payload.get("track_count") or 1)),
            )
        except (UnsafeManagedPathError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        if not preflight.allowed:
            raise HTTPException(status_code=507, detail=preflight.to_dict())
        try:
            meeting = persistence.create_meeting(
                meeting_id=meeting_id,
                title=str(payload.get("title") or "").strip() or None,
                now_ms=time.time_ns() // 1_000_000,
                material_set_id=material_set_id, expected_material_set_revision=expected_revision,
                idempotency_key=creation_key, creation_fingerprint=fingerprint, storage_preflight=preflight.to_dict(),
            )
        except (KnowledgeConflict, KnowledgeScopeError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"meeting": meeting, "storage_preflight": preflight.to_dict(), "material_set": meeting.get("material_set")}

    def update_v2_meeting(self, meeting_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        try:
            title = _validated_v2_meeting_title(payload.get("title"))
            meeting = persistence.update_meeting_title(
                meeting_id=meeting_id,
                title=title,
                title_source="user",
                now_ms=time.time_ns() // 1_000_000,
            )
            snapshot = _v2_snapshot_with_meeting_metadata(persistence, meeting_id)
            snapshot = self._decorate_v2_snapshot(snapshot, meeting_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="meeting not found") from None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"meeting": meeting, "snapshot": snapshot}

    def register_meetings(self, router: APIRouter) -> None:
        router.put("/v2/meetings/{meeting_id}/preparation")(self.put_v2_meeting_preparation)
        router.post("/v2/meetings", status_code=201)(self.create_v2_meeting)
        router.patch("/v2/meetings/{meeting_id}")(self.update_v2_meeting)
