from __future__ import annotations

import asyncio
import hmac
import os
import time
import uuid
from typing import Any

import structlog
from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import RedirectResponse

from meeting_copilot_web_mvp import capability_status
from meeting_copilot_web_mvp.capability_pack_manager import CapabilityPackError
from meeting_copilot_web_mvp.data_governance import DataGovernanceService
from meeting_copilot_web_mvp.local_api_auth import (
    BOOTSTRAP_PATH,
    SESSION_COOKIE_NAME,
    health_proof,
    session_cookie_value,
)
from meeting_copilot_web_mvp.meeting_preparation import MeetingPreparationStore
from meeting_copilot_web_mvp.v2_persistence import REVIEW_DOCUMENT_KINDS, V2Persistence

from ..services.app_constants import _log


class HealthMixin:
    async def _structured_request_logging(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        start = time.perf_counter()
        _log.info("request.start")
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = round((time.perf_counter() - start) * 1000, 2)
            _log.error("request.error", duration_ms=duration_ms, exc_info=True)
            raise
        duration_ms = round((time.perf_counter() - start) * 1000, 2)
        _log.info("request.end", status_code=response.status_code, duration_ms=duration_ms)
        response.headers["x-request-id"] = request_id
        return response

    def desktop_bootstrap(self, token: str, next: str = "/workbench") -> Response:
        if not self.local_api_token:
            raise HTTPException(status_code=404, detail="desktop bootstrap is disabled")
        if next not in {"/workbench", "/workbench-v2"}:
            raise HTTPException(status_code=422, detail="desktop bootstrap target is invalid")
        if not hmac.compare_digest(token, self.local_api_token):
            raise HTTPException(status_code=403, detail="desktop bootstrap token is invalid")
        response = RedirectResponse(next, status_code=303)
        response.set_cookie(
            SESSION_COOKIE_NAME,
            session_cookie_value(self.local_api_token),
            httponly=True,
            secure=False,
            samesite="strict",
            path="/",
        )
        return response

    def health(self) -> dict[str, str]:
        result = {"status": "ok", "service": "meeting-copilot-web-mvp"}
        if self.local_api_token:
            result["instance_proof"] = health_proof(self.local_api_token)
        return result

    def application_schema_diagnostics(self) -> dict[str, object]:
        return dict(self.application_schema_migration_report)

    async def v2_local_capability_status(self) -> dict[str, Any]:
        if self.capability_manager is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "capability_storage_unavailable",
                    "message": "本地能力包存储不可用",
                },
            )
        return capability_status.local_runtime_status(self.capability_manager.status(), os.environ)

    async def v2_import_local_capability_package(
        self,
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        if self.capability_manager is None:
            await file.close()
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "capability_storage_unavailable",
                    "message": "本地能力包存储不可用",
                },
            )
        try:
            return await asyncio.to_thread(
                self.capability_manager.install_file,
                file.file,
                filename=file.filename or "",
            )
        except CapabilityPackError as exc:
            status_code = 422
            if exc.code == "base_runtime_unavailable":
                status_code = 503
            elif exc.code == "insufficient_disk_space":
                status_code = 507
            raise HTTPException(
                status_code=status_code,
                detail={"code": exc.code, "message": exc.public_message},
            ) from exc
        except OSError as exc:
            _log.error(
                "meeting.capability_package.import_failed",
                error_class=type(exc).__name__,
            )
            raise HTTPException(
                status_code=500,
                detail={
                    "code": "capability_import_io_error",
                    "message": "离线能力包导入失败，请检查磁盘空间后重试",
                },
            ) from exc
        finally:
            await file.close()

    def _require_v2_persistence(self) -> V2Persistence:
        if self.v2_persistence is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "v2_persistence_unavailable",
                    "message": "V2 meeting state requires a persistent data directory",
                },
            )
        return self.v2_persistence

    def _require_data_governance(self) -> DataGovernanceService:
        if self.data_governance_service is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "data_governance_unavailable",
                    "message": "Data governance requires a persistent local data directory",
                },
            )
        return self.data_governance_service

    def _require_meeting_preparation_store(self) -> MeetingPreparationStore:
        if self.meeting_preparation_store is None:
            raise HTTPException(
                status_code=503,
                detail={
                    "error": "meeting_preparation_unavailable",
                    "message": "Meeting preparation requires a persistent data directory",
                },
            )
        return self.meeting_preparation_store

    def _review_document_kind(self, value: str) -> str:
        normalized = str(value or "").strip().lower()
        if normalized not in REVIEW_DOCUMENT_KINDS:
            raise HTTPException(status_code=422, detail="unsupported review document kind")
        return normalized

    def register_health(self, router: APIRouter) -> None:
        self.app.middleware("http")(self._structured_request_logging)
        router.get(BOOTSTRAP_PATH)(self.desktop_bootstrap)
        router.get("/health")(self.health)
        router.get("/v2/diagnostics/application-schema")(self.application_schema_diagnostics)
        router.get("/v2/local-capabilities")(self.v2_local_capability_status)
        router.post("/v2/local-capabilities/import")(self.v2_import_local_capability_package)
