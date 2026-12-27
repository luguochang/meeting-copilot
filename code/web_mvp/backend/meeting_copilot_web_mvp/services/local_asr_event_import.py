from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp.asr_live_events import ASR_LIVE_SOURCE, ASR_LIVE_TRACE_KIND, build_asr_live_events

from ..schemas.sessions import CreateAsrLiveSessionFromEventFileRequest
from .app_constants import LOCAL_ASR_FILE_SAFETY_FLAGS
from .live_history import _asr_live_event_source_metadata
from .local_event_files import (
    _display_local_asr_events_path,
    _load_local_asr_events,
    _local_asr_event_file_error_detail,
    _local_asr_input_event_counts,
    _local_asr_live_event_counts,
    _local_asr_llm_statuses,
    _validate_local_asr_event_contract,
    _validate_local_asr_events_path,
)


class LocalAsrEventImportMixin:
    def create_asr_live_session_from_local_event_file(
        self,
        payload: CreateAsrLiveSessionFromEventFileRequest,
    ) -> dict[str, Any]:
        events_path, streaming_events = self._read_validated_local_event_file(payload)
        try:
            live_events = build_asr_live_events(
                session_id=payload.session_id,
                provider=payload.provider,
                streaming_events=streaming_events,
                is_mock=False,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail=_local_asr_event_file_error_detail(
                    ingest_status="blocked_by_event_contract",
                    events_path=events_path,
                    provider=payload.provider,
                    session_id=payload.session_id,
                    validation_errors=[str(exc)],
                    input_event_counts=_local_asr_input_event_counts(streaming_events),
                ),
            ) from exc

        display_path, record = self._persist_local_event_import(events_path, payload, live_events, streaming_events)

        live_event_counts = _local_asr_live_event_counts(live_events)
        return {
            "session_id": payload.session_id,
            "ingest_mode": "local_asr_event_file",
            "events_path": display_path,
            "event_source": _asr_live_event_source_metadata(record),
            "input_event_counts": _local_asr_input_event_counts(streaming_events),
            "live_event_counts": live_event_counts,
            "all_llm_statuses": _local_asr_llm_statuses(live_events),
            "formal_card_creation_status": "not_created"
            if live_event_counts.get("suggestion_card", 0) == 0
            else "unexpected_card_created",
            "live_events": live_events,
            **LOCAL_ASR_FILE_SAFETY_FLAGS,
        }

    def _read_validated_local_event_file(self, payload):
        events_path = Path(payload.events_path)
        path_errors = _validate_local_asr_events_path(events_path)
        if path_errors:
            raise HTTPException(
                status_code=422,
                detail=_local_asr_event_file_error_detail(
                    ingest_status="blocked_by_path_validation",
                    events_path=events_path,
                    provider=payload.provider,
                    session_id=payload.session_id,
                    validation_errors=path_errors,
                ),
            )
        try:
            streaming_events = _load_local_asr_events(events_path)
        except (OSError, ValueError) as exc:
            raise HTTPException(
                status_code=422,
                detail=_local_asr_event_file_error_detail(
                    ingest_status="blocked_by_invalid_events_file",
                    events_path=events_path,
                    provider=payload.provider,
                    session_id=payload.session_id,
                    validation_errors=[str(exc)],
                ),
            ) from exc
        event_contract_errors = _validate_local_asr_event_contract(streaming_events)
        if event_contract_errors:
            raise HTTPException(
                status_code=422,
                detail=_local_asr_event_file_error_detail(
                    ingest_status="blocked_by_event_contract",
                    events_path=events_path,
                    provider=payload.provider,
                    session_id=payload.session_id,
                    validation_errors=event_contract_errors,
                    input_event_counts=_local_asr_input_event_counts(streaming_events),
                ),
            )
        return events_path, streaming_events

    def _persist_local_event_import(self, events_path, payload, live_events, streaming_events):
        display_path = _display_local_asr_events_path(events_path)
        record = {
            "session_id": payload.session_id,
            "provider": payload.provider,
            "source": ASR_LIVE_SOURCE,
            "trace_kind": ASR_LIVE_TRACE_KIND,
            "ingest_mode": "local_asr_event_file",
            "events_path": display_path,
            "events": live_events,
        }
        try:
            self.asr_live_repo.create(record)
        except ValueError as exc:
            detail = str(exc)
            if detail.startswith("ASR live session already exists:"):
                raise HTTPException(
                    status_code=422,
                    detail=_local_asr_event_file_error_detail(
                        ingest_status="blocked_by_duplicate_session",
                        events_path=events_path,
                        provider=payload.provider,
                        session_id=payload.session_id,
                        validation_errors=[detail],
                        input_event_counts=_local_asr_input_event_counts(streaming_events),
                    ),
                ) from exc
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return display_path, record
