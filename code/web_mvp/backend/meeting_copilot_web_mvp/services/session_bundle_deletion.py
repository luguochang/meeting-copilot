from __future__ import annotations

import sqlite3

from fastapi import HTTPException, Response
from fastapi.responses import JSONResponse

from .app_constants import _log


class SessionBundleDeletionMixin:
    async def delete_session(self, session_id: str) -> Response:
        try:
            try:
                asr_live_record = self.asr_live_repo.get(session_id)
            except KeyError:
                asr_live_record = None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            return self._bundle_live_record_read_error(session_id, exc)

        try:
            session_known = bool(asr_live_record) or self.repo.exists(session_id)
            if self.persistence_coordinator is not None:
                session_known = session_known or bool(self.persistence_coordinator.pending_audio_cleanup(session_id))
            if self.v2_persistence is not None:
                session_known = session_known or self.v2_persistence.meeting_exists(session_id)
            session_known = session_known or bool(self.active_v2_capture_tasks.get(session_id))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            raise HTTPException(
                status_code=500,
                detail={
                    "error": "session_delete_preflight_failed",
                    "error_class": type(exc).__name__,
                },
            ) from exc
        v2_deletion_job = await self._begin_deletion_fence(session_id) if session_known else None

        if self.persistence_coordinator is not None:
            return await self._delete_coordinated_session_bundle(session_id, v2_deletion_job)

        return await self._delete_uncoordinated_session_bundle(session_id, asr_live_record, v2_deletion_job)

    def _bundle_live_record_read_error(self, session_id, exc):
        _log.error(
            "session.read_live_record_before_delete_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": False,
                "live_session_record_deleted": False,
                "delete_scope": {
                    "session_record": "retained_not_attempted",
                    "live_session_record": "read_failed",
                    "audio": "retained_not_attempted",
                },
                "errors": [
                    {
                        "scope": "live_session_record",
                        "code": "read_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _bundle_delete_error(self, session_id, exc):
        _log.error(
            "session.atomic_bundle_delete_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": False,
                "live_session_record_deleted": False,
                "delete_scope": {
                    "session_record": "retained_after_rollback",
                    "live_session_record": "retained_after_rollback",
                    "audio": "retained_not_attempted",
                },
                "errors": [
                    {
                        "scope": "session_bundle",
                        "code": "delete_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _bundle_audio_cleanup_error(self, session_id, exc, outcome):
        _log.error(
            "session.delete_audio_pending_retry",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=207,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": bool(outcome.get("session_record_deleted")),
                "live_session_record_deleted": bool(outcome.get("live_session_record_deleted")),
                "audio_cleanup_pending": True,
                "delete_scope": {
                    "session_record": "deleted",
                    "live_session_record": "deleted",
                    "audio": "cleanup_pending",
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

    def _bundle_cleanup_completion_error(self, session_id, exc, outcome):
        _log.error(
            "session.clear_audio_cleanup_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=207,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": bool(outcome.get("session_record_deleted")),
                "live_session_record_deleted": bool(outcome.get("live_session_record_deleted")),
                "audio_cleanup_pending": True,
                "delete_scope": {
                    "session_record": "deleted",
                    "live_session_record": "deleted",
                    "audio": "cleanup_pending",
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

    def _uncoordinated_session_delete_error(self, session_id, exc):
        _log.error(
            "session.delete_record_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": False,
                "live_session_record_deleted": False,
                "delete_scope": {
                    "session_record": "delete_failed",
                    "live_session_record": "retained_not_attempted",
                    "audio": "retained_not_attempted",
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

    def _uncoordinated_live_delete_error(self, session_id, exc, session_deleted):
        _log.error(
            "session.delete_live_record_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": session_deleted,
                "live_session_record_deleted": False,
                "delete_scope": {
                    "session_record": "deleted" if session_deleted else "not_present",
                    "live_session_record": "delete_failed",
                    "audio": "retained_not_attempted",
                },
                "errors": [
                    {
                        "scope": "live_session_record",
                        "code": "delete_failed",
                        "error_type": type(exc).__name__,
                    }
                ],
            },
        )

    def _uncoordinated_audio_delete_error(self, session_id, exc, session_deleted, asr_live_deleted):
        _log.error(
            "session.delete_audio_failed",
            session_id=session_id,
            error_type=type(exc).__name__,
        )
        return JSONResponse(
            status_code=207,
            content={
                "session_id": session_id,
                "deleted": False,
                "session_record_deleted": session_deleted,
                "live_session_record_deleted": asr_live_deleted,
                "delete_scope": {
                    "session_record": "deleted" if session_deleted else "not_present",
                    "live_session_record": "deleted" if asr_live_deleted else "not_present",
                    "audio": "delete_failed",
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

    async def _delete_coordinated_session_bundle(self, session_id, v2_deletion_job):
        try:
            outcome = self.persistence_coordinator.delete_session_bundle(session_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"session not found: {session_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            return self._bundle_delete_error(session_id, exc)

        audio_cleanup = outcome.get("audio_cleanup")
        if audio_cleanup is not None:
            try:
                self._delete_audio_asset_locked(
                    session_id,
                    dict(audio_cleanup),
                )
            except (OSError, ValueError) as exc:
                return self._bundle_audio_cleanup_error(session_id, exc, outcome)
            try:
                self.persistence_coordinator.clear_pending_audio_cleanup(session_id)
            except (OSError, sqlite3.Error) as exc:
                return self._bundle_cleanup_completion_error(session_id, exc, outcome)
        await self._complete_deletion_facts(v2_deletion_job)
        return Response(status_code=204)

    async def _delete_uncoordinated_session_bundle(self, session_id, asr_live_record, v2_deletion_job):
        try:
            session_deleted = self.repo.delete(session_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            return self._uncoordinated_session_delete_error(session_id, exc)
        try:
            asr_live_deleted = self.asr_live_repo.delete(session_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except (OSError, sqlite3.Error) as exc:
            return self._uncoordinated_live_delete_error(session_id, exc, session_deleted)
        deleted = session_deleted or asr_live_deleted
        if not deleted:
            raise HTTPException(status_code=404, detail=f"session not found: {session_id}")
        if asr_live_record is not None:
            try:
                self._delete_audio_asset_locked(
                    session_id,
                    dict(asr_live_record.get("audio") or {}),
                )
            except (OSError, ValueError) as exc:
                return self._uncoordinated_audio_delete_error(session_id, exc, session_deleted, asr_live_deleted)
        await self._complete_deletion_facts(v2_deletion_job)
        return Response(status_code=204)
