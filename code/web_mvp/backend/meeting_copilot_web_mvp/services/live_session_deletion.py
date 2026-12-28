from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from .app_constants import _log


class LiveSessionDeletionMixin:
    async def delete_asr_live_session(self, session_id: str) -> Any:
        record: dict[str, Any] | None
        try:
            record = self.asr_live_repo.get(session_id)
        except KeyError as exc:
            if self.persistence_coordinator is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"ASR live session not found: {session_id}",
                ) from exc
            try:
                pending_cleanup = self.persistence_coordinator.pending_audio_cleanup(session_id)
            except ValueError as pending_exc:
                raise HTTPException(status_code=422, detail=str(pending_exc)) from pending_exc
            except (OSError, sqlite3.Error) as pending_exc:
                return self._live_cleanup_read_error(session_id, pending_exc)
            if pending_cleanup is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"ASR live session not found: {session_id}",
                ) from exc
            record = None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            return self._live_deletion_read_error(session_id, exc)

        v2_deletion_job = await self._begin_deletion_fence(session_id)
        if self.persistence_coordinator is not None:
            return await self._delete_coordinated_live_session(session_id, v2_deletion_job)

        return await self._delete_uncoordinated_live_session(record, session_id, v2_deletion_job)

    def _live_cleanup_read_error(self, session_id, pending_exc):
        _log.error(
            "asr.session.read_cleanup_before_delete_failed",
            session_id=session_id,
            error_type=type(pending_exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": False,
                "delete_scope": {
                    "session_record": "read_failed",
                    "transcript_events": "retained_unknown",
                    "suggestion_cards": "retained_unknown",
                    "approach_cards": "retained_unknown",
                    "minutes": "retained_unknown",
                    "audio": "cleanup_state_read_failed",
                    "exports": "not_tracked_by_live_session_repo",
                    "evidence_bundle": "not_tracked_by_live_session_repo",
                },
                "errors": [
                    {
                        "scope": "audio_cleanup_job",
                        "code": "read_failed",
                        "error_type": type(pending_exc).__name__,
                    }
                ],
            },
        )

    def _live_deletion_read_error(self, session_id, exc):
        _log.error(
            "asr.session.read_before_delete_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": False,
                "delete_scope": {
                    "session_record": "read_failed",
                    "transcript_events": "retained_unknown",
                    "suggestion_cards": "retained_unknown",
                    "approach_cards": "retained_unknown",
                    "minutes": "retained_unknown",
                    "audio": "retained_not_attempted",
                    "exports": "not_tracked_by_live_session_repo",
                    "evidence_bundle": "not_tracked_by_live_session_repo",
                },
                "errors": [
                    {
                        "scope": "session_record",
                        "code": "read_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _live_coordinated_delete_error(self, session_id, exc):
        _log.error(
            "asr.session.atomic_delete_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": False,
                "delete_scope": {
                    "session_record": "retained_after_rollback",
                    "transcript_events": "retained_after_rollback",
                    "suggestion_cards": "retained_after_rollback",
                    "approach_cards": "retained_after_rollback",
                    "minutes": "retained_after_rollback",
                    "audio": "retained_not_attempted",
                    "exports": "not_tracked_by_live_session_repo",
                    "evidence_bundle": "not_tracked_by_live_session_repo",
                },
                "errors": [
                    {
                        "scope": "session_record",
                        "code": "delete_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _live_asset_cleanup_error(self, session_id, exc):
        _log.error(
            "asr.session.delete_audio_pending_retry",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=207,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": True,
                "audio_cleanup_pending": True,
                "delete_scope": {
                    "session_record": "deleted",
                    "transcript_events": "deleted_with_session_record",
                    "suggestion_cards": "deleted_with_session_record",
                    "approach_cards": "deleted_with_session_record",
                    "minutes": "deleted_with_session_record",
                    "audio": "cleanup_pending",
                    "exports": "not_tracked_by_live_session_repo",
                    "evidence_bundle": "not_tracked_by_live_session_repo",
                },
                "errors": [
                    {
                        "scope": "audio",
                        "code": "cleanup_pending",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _live_cleanup_completion_error(self, session_id, exc):
        _log.error(
            "asr.session.clear_audio_cleanup_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=207,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": True,
                "audio_cleanup_pending": True,
                "delete_scope": {
                    "session_record": "deleted",
                    "transcript_events": "deleted_with_session_record",
                    "suggestion_cards": "deleted_with_session_record",
                    "approach_cards": "deleted_with_session_record",
                    "minutes": "deleted_with_session_record",
                    "audio": "cleanup_pending",
                    "exports": "not_tracked_by_live_session_repo",
                    "evidence_bundle": "not_tracked_by_live_session_repo",
                },
                "errors": [
                    {
                        "scope": "audio_cleanup_job",
                        "code": "clear_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _live_record_delete_error(self, session_id, exc):
        _log.error(
            "asr.session.delete_record_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": False,
                "delete_scope": {
                    "session_record": "delete_failed",
                    "transcript_events": "retained_with_session_record",
                    "suggestion_cards": "retained_with_session_record",
                    "approach_cards": "retained_with_session_record",
                    "minutes": "retained_with_session_record",
                    "audio": "retained_not_attempted",
                    "exports": "not_tracked_by_live_session_repo",
                    "evidence_bundle": "not_tracked_by_live_session_repo",
                },
                "errors": [
                    {
                        "scope": "session_record",
                        "code": "delete_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _live_uncoordinated_asset_error(self, session_id, exc):
        _log.error(
            "asr.session.delete_audio_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=207,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": True,
                "delete_scope": {
                    "session_record": "deleted",
                    "transcript_events": "deleted_with_session_record",
                    "suggestion_cards": "deleted_with_session_record",
                    "approach_cards": "deleted_with_session_record",
                    "minutes": "deleted_with_session_record",
                    "audio": "delete_failed",
                    "exports": "not_tracked_by_live_session_repo",
                    "evidence_bundle": "not_tracked_by_live_session_repo",
                },
                "errors": [
                    {
                        "scope": "audio",
                        "code": "delete_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    async def _delete_coordinated_live_session(self, session_id, v2_deletion_job):
        try:
            outcome = self.persistence_coordinator.delete_live_session(session_id)
        except KeyError as exc:
            raise HTTPException(
                status_code=404,
                detail=f"ASR live session not found: {session_id}",
            ) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            return self._live_coordinated_delete_error(session_id, exc)

        audio_cleanup = outcome.get("audio_cleanup")
        audio_delete_status = "not_present"
        if audio_cleanup is not None:
            try:
                audio_delete_status = self._delete_audio_asset_locked(
                    session_id,
                    dict(audio_cleanup),
                )
            except (OSError, ValueError) as exc:
                return self._live_asset_cleanup_error(session_id, exc)
            try:
                self.persistence_coordinator.clear_pending_audio_cleanup(session_id)
            except (OSError, sqlite3.Error) as exc:
                return self._live_cleanup_completion_error(session_id, exc)
        await self._complete_deletion_facts(v2_deletion_job)
        _log.info("asr.session.deleted", session_id=session_id)
        return {
            "session_id": session_id,
            "deleted": True,
            "session_record_deleted": True,
            "delete_scope": {
                "session_record": "deleted",
                "transcript_events": "deleted_with_session_record",
                "suggestion_cards": "deleted_with_session_record",
                "approach_cards": "deleted_with_session_record",
                "minutes": "deleted_with_session_record",
                "audio": audio_delete_status,
                "exports": "not_tracked_by_live_session_repo",
                "evidence_bundle": "not_tracked_by_live_session_repo",
            },
        }

    async def _delete_uncoordinated_live_session(self, record, session_id, v2_deletion_job):
        assert record is not None
        try:
            removed = self.asr_live_repo.delete(session_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            return self._live_record_delete_error(session_id, exc)
        if not removed:
            raise HTTPException(status_code=404, detail=f"ASR live session not found: {session_id}")
        try:
            audio_delete_status = self._delete_audio_asset_locked(
                session_id,
                dict(record.get("audio") or {}),
            )
        except (OSError, ValueError) as exc:
            return self._live_uncoordinated_asset_error(session_id, exc)
        await self._complete_deletion_facts(v2_deletion_job)
        _log.info("asr.session.deleted", session_id=session_id)
        return {
            "session_id": session_id,
            "deleted": True,
            "session_record_deleted": True,
            "delete_scope": {
                "session_record": "deleted",
                "transcript_events": "deleted_with_session_record",
                "suggestion_cards": "deleted_with_session_record",
                "approach_cards": "deleted_with_session_record",
                "minutes": "deleted_with_session_record",
                "audio": audio_delete_status,
                "exports": "not_tracked_by_live_session_repo",
                "evidence_bundle": "not_tracked_by_live_session_repo",
            },
        }
