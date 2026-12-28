"""Local-only management of the pinned, lightweight speech model."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..asr.engine_lifecycle import EngineBusy
from ..asr.engine_registry import EngineError
from ..local_api_auth import _origin_is_allowed
from ..runtime_paths import resolve_data_root
from ..services.model_archive import ModelArchiveError
from ..services.model_catalog import MODEL_ID
from ..services.model_manager import ModelManager
from ..services.model_upload import UploadTooLarge


# The endpoint streams the body itself, before FastAPI could spool an unbounded upload.
_UPLOAD_SCHEMA = {
    "requestBody": {
        "required": True,
        "content": {"multipart/form-data": {"schema": {
            "type": "object", "required": ["file"],
            "properties": {
                "file": {"type": "string", "format": "binary"},
                "model_id": {"type": "string", "enum": [MODEL_ID]},
            },
        }}},
    }
}


class ModelChoice(BaseModel):
    model_id: str


class DownloadChoice(ModelChoice):
    source: Literal["auto", "site_mirror", "official_github"] = "auto"


class ModelLocation(BaseModel):
    models_dir: str = Field(min_length=1, max_length=4096)


def _local_origin(request: Request):
    if not _origin_is_allowed(dict(request.headers)):
        raise HTTPException(403, detail={"message": "请从本机工作台管理模型。"})


def _model(model_id: str):
    if model_id != MODEL_ID:
        raise HTTPException(404, detail={"message": "不支持的语音模型。"})


@contextmanager
def _translate_error():
    try:
        yield
    except EngineBusy as exc:
        raise HTTPException(409, detail={"message": str(exc)}) from None
    except EngineError as exc:
        raise HTTPException(503, detail={"message": str(exc)}) from None
    except UploadTooLarge as exc:
        raise HTTPException(413, detail={"message": str(exc)}) from None
    except (ModelArchiveError, ValueError) as exc:
        raise HTTPException(422, detail={"message": str(exc)}) from None
    except (OSError, RuntimeError):
        raise HTTPException(422, detail={"message": "无法访问模型目录或配置，请检查本地路径和读写权限。"}) from None


def _run(operation, *args):
    with _translate_error():
        return operation(*args)


def mount_models(ctx):
    service = ModelManager(ctx.data_dir_path or resolve_data_root(), ctx.engines, ctx.v2_persistence)
    ctx.app.state.model_manager = service
    ctx.app.router.add_event_handler("shutdown", service.close)
    router = APIRouter(prefix="/v2/models", dependencies=[Depends(_local_origin)])

    @router.get("/catalog")
    def catalog():
        return _run(service.catalog)

    @router.get("/config")
    def config():
        return _run(service.config)

    @router.put("/config")
    def configure(payload: ModelLocation):
        return _run(service.configure, payload.models_dir)

    @router.post("/download")
    def download(payload: DownloadChoice):
        _model(payload.model_id)
        return _run(service.start, payload.source)

    @router.post("/import-archive", openapi_extra=_UPLOAD_SCHEMA)
    async def import_archive(request: Request):
        with _translate_error():
            return await service.import_archive(request)

    @router.get("/download/{model_id}")
    def progress(model_id: str):
        _model(model_id)
        return _run(service.status)

    @router.post("/download/{model_id}/cancel")
    def cancel(model_id: str):
        _model(model_id)
        return _run(service.cancel)

    @router.post("/activate")
    def activate(payload: ModelChoice):
        _model(payload.model_id)
        return _run(service.activate)

    ctx.app.include_router(router)
