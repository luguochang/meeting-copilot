from __future__ import annotations

import asyncio
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import FileResponse

from meeting_copilot_web_mvp import asr_refiner, asr_resource_guard, batch_transcribe

from ..services import file_asr_profile, sherpa_batch_transcribe


def _light_readiness(batch: dict, suffix: str) -> dict[str, str]:
    provider = batch["provider"]
    if not batch["available"]:
        return {"state": "unavailable", "provider": provider, "reason": batch["status"],
                "message": sherpa_batch_transcribe.MISSING_MODEL_MESSAGE}
    if not batch["formats"][suffix]["available"]:
        return {"state": "unavailable", "provider": provider, "reason": "converter_missing",
                "message": f"本机缺少转换 {suffix.upper()} 文件所需的 FFmpeg。"}
    return {"state": "ready", "provider": provider, "reason": "file_asr_ready",
            "message": "本地轻量语音模型已就绪，可导入录音。"}


class RecordingImportMixin:
    def get_recording_import_readiness(self, extension: str) -> dict[str, str]:
        suffix = extension.lower().removeprefix(".")
        if suffix not in {"wav", "mp3", "m4a", "aac", "flac", "mp4", "mov"}:
            raise HTTPException(status_code=422, detail="不支持此导入格式。")
        with file_asr_profile.workspace(self.data_dir_path):
            batch = batch_transcribe.capability_status()
        if batch.get("provider") == sherpa_batch_transcribe.PROVIDER:
            return _light_readiness(batch, suffix)
        warm = False
        if not batch["available"]:
            if asr_refiner.refinement_capability().get("status") != "ready":
                return {
                    "state": "unavailable",
                    "reason": "file_model_missing",
                    "message": "本机离线文件转写组件或模型尚未就绪。",
                }
            worker = asr_refiner.refiner_worker_status()
            if worker.get("recovery_required") or worker.get("cleanup_incomplete"):
                return {
                    "state": "unavailable",
                    "reason": "worker_recovery_required",
                    "message": "离线文件转写进程需要恢复，可保存原件后在会议中重新开始。",
                }
            warm = worker.get("process_ready") is True
        if suffix != "wav" and batch["components"]["ffmpeg"]["status"] != "ready":
            return {
                "state": "unavailable",
                "reason": "converter_missing",
                "message": f"本机缺少转换 {suffix.upper()} 文件所需的 FFmpeg。",
            }
        try:
            if not warm and asr_resource_guard.cold_start_busy():
                raise asr_resource_guard.AsrResourceError("asr_cold_start_busy")
            check = asr_resource_guard.check_capacity(
                asr_resource_guard.WARM_INFERENCE_PROFILE if warm else asr_resource_guard.COLD_LOAD_PROFILE
            )
        except asr_resource_guard.AsrResourceError as error:
            return {
                "state": "unknown" if error.code == "asr_resource_probe_failed" else "unavailable",
                "reason": error.code,
                "message": error.safe_message,
            }
        if not check.checked:
            return {
                "state": "unknown",
                "reason": "memory_not_measured",
                "message": "本机文件转写组件已就绪，当前平台未提供可用内存读数。",
            }
        return {
            "state": "ready",
            "reason": "file_asr_ready",
            "message": f"本机可离线转写 {suffix.upper()} 文件。开始转写时会按实际录音重新检查资源。",
        }

    def get_v2_recording_import_job(self, meeting_id: str) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        jobs = persistence.list_import_jobs(meeting_id=meeting_id)
        if not jobs:
            raise HTTPException(status_code=404, detail="recording import job not found")
        return {"import_job": self._public_import_job(jobs[0])}

    def get_v2_import_original(self, meeting_id: str) -> FileResponse:
        jobs = self._require_v2_persistence().list_import_jobs(meeting_id=meeting_id)
        path = self._retained_import_source(jobs[0]) if jobs else None
        if path is None:
            raise HTTPException(status_code=404, detail="这场会议没有可下载的完整导入原件。")
        return FileResponse(path, media_type="application/octet-stream", filename=jobs[0]["original_filename"])

    async def retry_v2_recording_import_job(
        self,
        meeting_id: str,
        response: Response,
    ) -> dict[str, Any]:
        persistence = self._require_v2_persistence()
        jobs = await asyncio.to_thread(
            persistence.list_import_jobs,
            meeting_id=meeting_id,
        )
        if not jobs:
            raise HTTPException(status_code=404, detail="recording import job not found")
        current = jobs[0]
        if current.get("status") != "failed" and not (
            current.get("status") == "pending" and current.get("error_class") == "user_deferred"
        ):
            raise HTTPException(
                status_code=409,
                detail="only a failed recording import job can be retried",
            )
        if self._retained_import_source(current) is None:
            raise HTTPException(
                status_code=409,
                detail="保存的原始录音已缺失或不完整，请重新选择原文件导入。",
            )
        retry_import_job = getattr(persistence, "retry_import_job", None)
        if not callable(retry_import_job):
            raise HTTPException(
                status_code=503,
                detail="durable recording import retry persistence is unavailable",
            )
        recovery_token = object()
        if self.import_manual_recoveries.setdefault(str(current["id"]), recovery_token) is not recovery_token:
            raise HTTPException(status_code=409, detail="a recording import retry is already pending")
        try:
            retried = await asyncio.to_thread(
                retry_import_job,
                job_id=str(current["id"]),
                now_ms=time.time_ns() // 1_000_000,
            )
        except ValueError as exc:
            if self.import_manual_recoveries.get(str(current["id"])) is recovery_token:
                self.import_manual_recoveries.pop(str(current["id"]), None)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except BaseException:
            if self.import_manual_recoveries.get(str(current["id"])) is recovery_token:
                self.import_manual_recoveries.pop(str(current["id"]), None)
            raise
        if retried is None:
            if self.import_manual_recoveries.get(str(current["id"])) is recovery_token:
                self.import_manual_recoveries.pop(str(current["id"]), None)
            raise HTTPException(
                status_code=409,
                detail="recording import job could not be retried",
            )
        self.recording_import_wake_event.set()
        response.headers["Location"] = f"/v2/meetings/{meeting_id}/import-job"
        return {"meeting_id": meeting_id, "import_job": self._public_import_job(retried)}

    def register_recording_import(self, router: APIRouter) -> None:
        router.get("/v2/recording-import/readiness")(self.get_recording_import_readiness)
        router.post("/v2/meetings/import-audio", status_code=202)(self.import_v2_meeting_audio)
        router.get("/v2/meetings/{meeting_id}/import-job")(self.get_v2_recording_import_job)
        router.get("/v2/meetings/{meeting_id}/import-job/original")(self.get_v2_import_original)
        router.post("/v2/meetings/{meeting_id}/import-job/retry", status_code=202)(self.retry_v2_recording_import_job)
