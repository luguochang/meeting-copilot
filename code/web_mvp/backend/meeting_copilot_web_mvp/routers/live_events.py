from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Response

from meeting_copilot_web_mvp import auto_suggestion_orchestrator
from meeting_copilot_web_mvp.asr_live_events import render_asr_sse_events
from meeting_copilot_web_mvp.canonical_transcript import project_canonical_transcript

from ..schemas.sessions import PatchAutoSuggestionStatusRequest
from ..services.execution_previews import (
    _candidate_events_from_record,
    _execution_previews_from_record,
    _request_draft_events_from_record,
)
from ..services.live_history import (
    _asr_live_event_source_metadata,
    _asr_live_formal_derivation_projection,
    _asr_live_session_hidden_from_default_history,
    _asr_live_session_summary,
)


class LiveEventsMixin:
    def list_asr_live_sessions(self, include_demo: bool = False) -> dict[str, Any]:
        try:
            records = self.asr_live_repo.list()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        records = [self._migrate_asr_live_quality_record(record) for record in records]
        if not include_demo:
            records = [record for record in records if not _asr_live_session_hidden_from_default_history(record)]
        sessions = sorted(
            (_asr_live_session_summary(record) for record in records),
            key=lambda session: (
                int(session.get("last_activity_at_ms") or 0),
                int(session.get("created_at_ms") or 0),
                str(session.get("session_id") or ""),
            ),
            reverse=True,
        )
        return {"session_count": len(sessions), "sessions": sessions}

    def _meeting_audio_receipt(self, session_id: str, audio: dict) -> dict:
        # A WS receipt only covers one connection. A later successful END
        # cannot certify an unknown gap on a previous connection.
        if not audio.get("capture_receipt"):
            return audio
        chunks = self.v2_persistence.list_audio_chunks(session_id)
        integrity = self.v2_persistence.recording_integrity(session_id, chunks)
        if not integrity:
            return audio
        if integrity["gaps"]:
            audio.update(status="partial", audio_status="partial", recording_saved=False)
        return {**audio, **integrity}

    def get_asr_live_session_events(self, session_id: str) -> dict[str, Any]:
        try:
            record = self._get_asr_live_record_for_derivation(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        summary = _asr_live_session_summary(record)
        event_source = _asr_live_event_source_metadata(record)
        derivation_projection = _asr_live_formal_derivation_projection(record, event_source)
        audio = dict(record.get("audio") or {})
        # The V2 recording/export ledger is the durable source of truth. A
        # legacy live-session projection may lag briefly when export completes
        # on its worker, so expose the committed WAV metadata here as well.
        if self.v2_persistence is not None:
            try:
                exports = self.v2_persistence.list_recording_exports(meeting_id=session_id)
                completed_export = next(
                    (
                        export
                        for export in exports
                        if str(export.get("status") or "") == "succeeded" and isinstance(export.get("output"), dict)
                    ),
                    None,
                )
                if completed_export is not None:
                    audio = {**audio, **dict(completed_export["output"])}
                audio = self._meeting_audio_receipt(session_id, audio)
            except (KeyError, ValueError):
                # The legacy session can exist before V2 recording setup. Keep
                # its projection intact rather than turning history into 5xx.
                pass
        return {
            "session_id": session_id,
            "provider": str(record.get("provider", "")),
            "event_source": event_source,
            "is_mock": bool(event_source.get("is_mock")),
            "provider_mode": str(record.get("provider_mode") or ("mock" if event_source.get("is_mock") else "real")),
            "asr_fallback_used": bool(record.get("asr_fallback_used", False)),
            "degradation_reasons": list(event_source.get("degradation_reasons") or []),
            "final_count": summary["final_count"],
            "non_empty_final_count": event_source["non_empty_final_count"],
            "non_empty_transcript": event_source["non_empty_transcript"],
            "source": record["source"],
            "trace_kind": record["trace_kind"],
            "events": record["events"],
            "canonical_transcript": project_canonical_transcript(
                session_id=session_id,
                events=list(record.get("events") or []),
            ),
            **derivation_projection,
            "auto_suggestion": auto_suggestion_orchestrator.status_from_record(record),
            "realtime_transcript_correction": dict(record.get("realtime_transcript_correction") or {}),
            "transcript_backfill": dict(record.get("transcript_backfill") or {}) or None,
            "settings_snapshot": dict(record.get("settings_snapshot") or {}),
            "llm_evidence": self._llm_session_evidence(session_id),
            "audio": audio,
        }

    def get_asr_live_session_events_sse(self, session_id: str) -> Response:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return Response(
            content=render_asr_sse_events(record["events"]),
            media_type="text/event-stream; charset=utf-8",
        )

    def get_asr_live_session_suggestion_candidates(self, session_id: str) -> dict[str, Any]:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        candidates = _candidate_events_from_record(record)
        return {
            "session_id": session_id,
            "source": record["source"],
            "trace_kind": record["trace_kind"],
            "candidate_count": len(candidates),
            "candidates": candidates,
        }

    def get_asr_live_session_llm_request_drafts(self, session_id: str) -> dict[str, Any]:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        request_drafts = _request_draft_events_from_record(record)
        return {
            "session_id": session_id,
            "source": record["source"],
            "trace_kind": record["trace_kind"],
            "request_draft_count": len(request_drafts),
            "request_drafts": request_drafts,
        }

    def get_asr_live_session_llm_execution_previews(self, session_id: str) -> dict[str, Any]:
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        execution_previews = _execution_previews_from_record(record)
        return {
            "session_id": session_id,
            "source": record["source"],
            "trace_kind": record["trace_kind"],
            "execution_preview_count": len(execution_previews),
            "execution_previews": execution_previews,
        }

    def get_asr_live_session_auto_suggestion_status(self, session_id: str) -> dict[str, Any]:
        record = self._get_asr_live_record_for_derivation(session_id)
        _overlay, status = auto_suggestion_orchestrator.apply_runtime_policy(
            record,
            self._current_auto_suggestion_runtime_policy(),
        )
        return {
            "session_id": session_id,
            "status": status,
        }

    def patch_asr_live_session_auto_suggestion_status(
        self,
        session_id: str,
        payload: PatchAutoSuggestionStatusRequest,
    ) -> dict[str, Any]:
        self._get_asr_live_record_for_derivation(session_id)

        def patch_latest(latest: dict[str, Any]) -> dict[str, Any]:
            updated, _status = auto_suggestion_orchestrator.patch_status(
                latest,
                paused=payload.paused,
            )
            return updated

        updated = self.asr_live_repo.update(session_id, patch_latest)
        status = auto_suggestion_orchestrator.status_from_record(updated)
        return {
            "session_id": session_id,
            "status": status,
        }

    def register_live_events(self, router: APIRouter) -> None:
        router.get("/live/asr/sessions")(self.list_asr_live_sessions)
        router.get("/live/asr/sessions/{session_id}/events")(self.get_asr_live_session_events)
        router.get("/live/asr/sessions/{session_id}/events.sse")(self.get_asr_live_session_events_sse)
        router.get("/live/asr/sessions/{session_id}/suggestion-candidates")(
            self.get_asr_live_session_suggestion_candidates
        )
        router.get("/live/asr/sessions/{session_id}/llm-request-drafts")(self.get_asr_live_session_llm_request_drafts)
        router.get("/live/asr/sessions/{session_id}/llm-execution-previews")(
            self.get_asr_live_session_llm_execution_previews
        )
        router.get("/live/asr/sessions/{session_id}/auto-suggestions/status")(
            self.get_asr_live_session_auto_suggestion_status
        )
        router.patch("/live/asr/sessions/{session_id}/auto-suggestions/status")(
            self.patch_asr_live_session_auto_suggestion_status
        )
