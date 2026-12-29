from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from typing import Any, Literal

from fastapi import HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from meeting_copilot_web_mvp import audio_assets
from meeting_copilot_web_mvp.data_governance import normalize_deletion_scope
from . import copilot_stream
from ..repositories.pi_copilot_events import EVENT_TYPE as COPILOT_STATUS
from ..repositories.recording_integrity import recording_status
from meeting_copilot_web_mvp.recording_status import recording_attempt_failed, recording_needs_assembly
from meeting_copilot_web_mvp.v2_persistence import DEFAULT_EVENT_PAGE_LIMIT, MAX_EVENT_PAGE_LIMIT


class MeetingAssetsMixin:
    async def delete_v2_meeting(
        self,
        meeting_id: str,
        request: Request,
        scope: Literal["recording", "derived", "transcript", "all"] = Query(default="all"),
    ) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        if not persistence.meeting_exists(meeting_id):
            raise HTTPException(status_code=404, detail=f"meeting not found: {meeting_id}")
        governance = self._require_data_governance()
        try:
            normalized_scope = normalize_deletion_scope(scope)
            meeting = persistence.get_meeting(meeting_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"meeting not found: {meeting_id}") from exc
        if normalized_scope == "derived" and str(meeting.get("state") or "") == "live":
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "active_ai_derivation",
                    "message": "结束会议后才能单独删除 AI 整理，避免实时任务再次写入。",
                },
            )
        cancelled_capture_count = 0
        if normalized_scope in {"recording", "transcript", "all"}:
            cancelled_capture_count = await self._cancel_meeting_capture_tasks(meeting_id)
        idempotency_key = self._deletion_request_key(request, normalized_scope, meeting_id)
        job: dict[str, Any] | None = None
        try:
            job = await asyncio.to_thread(
                governance.request_deletion,
                meeting_id=meeting_id,
                deletion_scope=normalized_scope,
                now_ms=time.time_ns() // 1_000_000,
                idempotency_key=idempotency_key,
            )
            completed = await asyncio.to_thread(
                governance.execute_deletion_job,
                job_id=str(job["id"]),
                now_ms=time.time_ns() // 1_000_000,
            )
        except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
            raise HTTPException(
                status_code=500,
                detail={
                    "error": "meeting_deletion_failed",
                    "job_id": str(job["id"]) if job is not None else None,
                    "error_class": type(exc).__name__,
                },
            ) from exc
        return {
            "deleted": True,
            "deletion_scope": normalized_scope,
            "cancelled_capture_count": cancelled_capture_count,
            "meeting_deleted": normalized_scope == "all",
            "deletion_job": completed,
        }

    def _deletion_request_key(self, request, normalized_scope, meeting_id):
        request_key = str(request.headers.get("idempotency-key") or "").strip()
        if len(request_key) > 200 or any(ord(character) < 32 for character in request_key):
            raise HTTPException(status_code=422, detail="Idempotency-Key is invalid")
        if request_key:
            idempotency_key = f"api.delete:{normalized_scope}:{meeting_id}:{request_key}"
        elif normalized_scope == "all":
            idempotency_key = f"meeting.delete:all:{meeting_id}"
        else:
            idempotency_key = f"api.delete:{normalized_scope}:{meeting_id}:{uuid.uuid4().hex}"
        return idempotency_key

    async def get_v2_meeting_events(
        self,
        meeting_id: str,
        request: Request,
        after_seq: int = 0,
        limit: int = DEFAULT_EVENT_PAGE_LIMIT,
        once: bool = False,
    ) -> Any:
        if after_seq < 0:
            raise HTTPException(status_code=422, detail="after_seq must be non-negative")
        if not 1 <= limit <= MAX_EVENT_PAGE_LIMIT:
            raise HTTPException(
                status_code=422,
                detail=f"limit must be between 1 and {MAX_EVENT_PAGE_LIMIT}",
            )
        persistence = self._require_v2_persistence()
        if "text/event-stream" in request.headers.get("accept", ""):
            return self._stream_meeting_events(after_seq, persistence, meeting_id, limit, once, request)
        try:
            page = await asyncio.to_thread(
                persistence.list_event_page,
                meeting_id,
                after_seq=after_seq,
                limit=limit,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {
            **page,
            "events": [self._public_meeting_event(event) for event in page["events"]],
        }

    def _public_meeting_event(self, event):
        if event["type"] == COPILOT_STATUS:
            payload = self.copilot_v2.events.visible_payload(event["meeting_id"], event["payload"])
            return {**event, "payload": payload}
        return self._decorate_v2_formal_event(event)

    def _stream_meeting_events(self, after_seq, persistence, meeting_id, limit, once, request):
        async def stream_events():
            cursor = after_seq
            with copilot_stream.subscribe(self, meeting_id, replay_only=once) as inbox:
                while not inbox.lagged:
                    page = await asyncio.to_thread(
                        persistence.list_event_page, meeting_id, after_seq=cursor, limit=limit,
                    )
                    # A model may finish while this poll is in flight. Deliver
                    # all preceding chunks before its durable terminal status.
                    for frame in inbox.drain():
                        yield frame
                    for raw in page["events"]:
                        event = self._public_meeting_event(raw)
                        cursor = max(cursor, int(event["seq"]))
                        encoded = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
                        yield f"id: {event['seq']}\nevent: {event['type']}\ndata: {encoded}\n\n"
                    if not page["events"]:
                        yield f": heartbeat after_seq={cursor}\n\n"
                    if once or await request.is_disconnected():
                        return
                    if not page["has_more"]:
                        async for frame in inbox.until_next_poll():
                            yield frame

        return StreamingResponse(
            stream_events(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    def get_v2_meeting_audio(self, meeting_id: str) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        if not persistence.meeting_exists(meeting_id):
            raise HTTPException(status_code=404, detail=f"meeting not found: {meeting_id}")
        chunks = persistence.list_audio_chunks(meeting_id)
        recordings = persistence.list_recording_sessions(meeting_id)
        exports = persistence.list_recording_exports(meeting_id=meeting_id)
        derivations = persistence.list_recording_derivations(meeting_id)
        track_states = self._audio_track_states(recordings, chunks, meeting_id)
        continuation_error_class = None
        try:
            path, continuous_asset = self._resolve_meeting_audio_asset(meeting_id, recordings)
        except (OSError, RuntimeError, ValueError) as exc:
            path = None
            continuous_asset = None
            continuation_error_class = type(exc).__name__
        recording_statuses = {str(recording["status"]) for recording in recordings}
        assembled_file = bool(path is not None and path.is_file() and not path.is_symlink())
        assembled = assembled_file and (not recordings or bool(self._default_meeting_audio_sources(recordings)))
        status = (
            "recording"
            if "active" in recording_statuses
            else "partial_failure"
            if continuation_error_class is not None
            or (any(recording_attempt_failed(row) for row in recordings) and "ready" in recording_statuses)
            else "failed"
            if any(recording_attempt_failed(row) for row in recordings)
            else "assembling"
            if any(recording_needs_assembly(row) for row in recordings)
            else "saved"
            if assembled
            else "unknown"
        )
        integrity = persistence.recording_integrity(meeting_id, chunks)
        return {
            "meeting_id": meeting_id,
            "status": recording_status(status, integrity),
            **integrity,
            "assembled": assembled,
            "playback_url": (f"/v2/meetings/{meeting_id}/audio/content" if assembled else None),
            "format": "wav" if assembled else None,
            "file_size_bytes": path.stat().st_size if assembled and path is not None else 0,
            "chunk_count": len(chunks),
            "duration_ms": self._meeting_audio_duration_ms(recordings, chunks),
            "tracks": sorted(
                {str(chunk["track_id"]) for chunk in chunks} | {str(recording["track_id"]) for recording in recordings}
            ),
            "expected_tracks": self._expected_meeting_audio_tracks(meeting_id, recordings),
            "continuous_asset": continuous_asset,
            "continuation_error_class": continuation_error_class,
            "track_states": track_states,
            "chunks": chunks,
            "recordings": recordings,
            "exports": exports,
            "derived_assets": derivations,
            "mixed_create_url": f"/v2/meetings/{meeting_id}/audio/mixed",
        }

    def _audio_track_states(self, recordings, chunks, meeting_id):
        track_states = []
        for recording in recordings:
            track_chunks = [
                chunk
                for chunk in chunks
                if chunk["track_id"] == recording["track_id"] and int(chunk["epoch"]) == int(recording["epoch"])
            ]
            track_states.append(
                {
                    **recording,
                    "first_sequence": (min(int(chunk["sequence"]) for chunk in track_chunks) if track_chunks else None),
                    "last_sequence": (max(int(chunk["sequence"]) for chunk in track_chunks) if track_chunks else None),
                    "first_timestamp_ms": (
                        min(int(chunk["timestamp_ms"]) for chunk in track_chunks) if track_chunks else None
                    ),
                    "last_timestamp_ms": (
                        max(int(chunk["timestamp_ms"]) for chunk in track_chunks) if track_chunks else None
                    ),
                    "playback_url": (
                        f"/v2/meetings/{meeting_id}/audio/tracks/"
                        f"{recording['track_id']}/content?epoch={recording['epoch']}"
                        if recording["status"] == "ready"
                        else None
                    ),
                }
            )
        return track_states

    def create_v2_meeting_mixed_audio(self, meeting_id: str) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        if not persistence.meeting_exists(meeting_id):
            raise HTTPException(status_code=404, detail=f"meeting not found: {meeting_id}")
        if self.data_dir_path is None:
            raise HTTPException(status_code=503, detail="meeting audio storage is unavailable")
        sources = self._require_mixing_sources(persistence, meeting_id)
        identity = persistence.mixed_recording_identity(meeting_id, sources)
        early_result = self._existing_mixed_recording(persistence, meeting_id, identity)
        if early_result is not None:
            return early_result
        try:
            with self._recording_asset_lock(meeting_id):
                output = audio_assets.derive_local_mixed_wav_asset(
                    data_dir=self.data_dir_path,
                    meeting_id=meeting_id,
                    asset_id=str(identity["asset_id"]),
                    sources=identity["sources"],
                )
                asset = persistence.register_mixed_recording_derivation(
                    meeting_id=meeting_id,
                    sources=identity["sources"],
                    output=output,
                    now_ms=time.time_ns() // 1_000_000,
                )
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(
                status_code=409,
                detail={"code": "mixed_audio_derivation_failed"},
            ) from exc
        return {"asset": asset}

    def _require_mixing_sources(self, persistence, meeting_id):
        recordings = persistence.list_recording_sessions(meeting_id)
        latest = {
            track_id: max(
                (recording for recording in recordings if recording["track_id"] == track_id),
                key=lambda recording: int(recording["epoch"]),
                default=None,
            )
            for track_id in ("microphone", "system_audio")
        }
        not_ready = {
            track_id: (
                {
                    "status": recording["status"],
                    "epoch": recording["epoch"],
                    "error_class": recording["error_class"],
                }
                if recording is not None
                else {"status": "missing", "epoch": None, "error_class": None}
            )
            for track_id, recording in latest.items()
            if recording is None or recording["status"] != "ready"
        }
        if not_ready:
            raise HTTPException(
                status_code=409,
                detail={"code": "audio_tracks_not_ready", "tracks": not_ready},
            )
        sources = [latest["microphone"], latest["system_audio"]]
        return sources

    def _existing_mixed_recording(self, persistence, meeting_id, identity):
        existing = next(
            (
                asset
                for asset in persistence.list_recording_derivations(meeting_id)
                if asset["asset_id"] == identity["asset_id"]
            ),
            None,
        )
        if existing is not None:
            existing_path = audio_assets.safe_audio_path(
                self.data_dir_path,
                str(existing["output_relative_path"]),
            )
            if (
                existing_path.is_file()
                and not existing_path.is_symlink()
                and existing_path.stat().st_size == int(existing["file_size_bytes"])
            ):
                current = audio_assets.audio_metadata_for_file(
                    data_dir=self.data_dir_path,
                    session_id=meeting_id,
                    relative_path=str(existing["output_relative_path"]),
                    source_type="local_derived_mix",
                    sample_rate_hz=None,
                    sample_count=None,
                )
                if current["sha256"] == existing["output_sha256"]:
                    return {"asset": existing}
        return None
