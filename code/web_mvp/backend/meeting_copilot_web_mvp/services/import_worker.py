from __future__ import annotations

import asyncio
import re
import subprocess
import time
from pathlib import Path
from typing import Any

from meeting_copilot_web_mvp import asr_resource_guard, audio_assets

from ..asr.engine_registry import legacy_funasr_visible
from .app_constants import _log
from .sherpa_batch_transcribe import MISSING_MODEL_MESSAGE


class ImportWorkerMixin:
    def _retained_import_source(self, job: dict[str, Any]) -> Path | None:
        if self.data_dir_path is None:
            return None
        relative = Path(job["source_relative_path"])
        if relative.parent not in {Path("audio_assets") / job["meeting_id"], Path("imports") / job["meeting_id"]}:
            return None
        try:
            path = audio_assets.safe_audio_path(self.data_dir_path, relative)
            if path != self.data_dir_path.resolve() / relative or not path.is_file():
                return None
            return path if path.stat().st_size == int(job["file_size_bytes"]) > 0 else None
        except (OSError, ValueError):
            return None

    def _public_import_job(self, job: dict[str, Any]) -> dict[str, Any]:
        available = self._retained_import_source(job) is not None
        deferred = job["status"] == "pending" and job.get("error_class") == "user_deferred"
        status = "deferred" if deferred else job["status"]
        result = {
            **job,
            "status": status,
            "source_available": available,
            "retryable": available and status in {"deferred", "failed"},
        }
        if not available and status in {"deferred", "failed"}:
            result["status"] = "failed"
            result["error_message"] = "本次导入未完成，保存的原始录音已缺失或不完整。请重新选择原文件导入。"
        return result

    def _recording_import_runtime_ready(self) -> bool:
        return self.v2_persistence is not None and all(
            callable(getattr(self.v2_persistence, method, None)) for method in self.import_runtime_methods
        )

    async def _update_recording_import_stage(
        self,
        *,
        job_id: str,
        stage: str,
        progress: int,
    ) -> dict[str, Any]:
        if self.v2_persistence is None:
            raise self._ImportLeaseLost("recording import persistence is unavailable")
        updated = await asyncio.to_thread(
            self.v2_persistence.update_import_job_stage,
            job_id=job_id,
            worker_id=self.import_worker_id,
            stage=stage,
            progress=progress,
            now_ms=time.time_ns() // 1_000_000,
            lease_ms=self.import_lease_ms,
        )
        if updated is None:
            raise self._ImportLeaseLost(f"recording import lease was lost: {job_id}")
        return updated

    async def _run_import_blocking_stage(
        self,
        *,
        job_id: str,
        stage: str,
        progress: int,
        function: Any,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        await self._update_recording_import_stage(
            job_id=job_id,
            stage=stage,
            progress=progress,
        )
        operation = asyncio.create_task(
            asyncio.to_thread(function, *args, **dict(kwargs or {})),
            name=f"recording-import-{stage}-{job_id}",
        )
        try:
            while True:
                done, _ = await asyncio.wait(
                    (operation,),
                    timeout=self.import_heartbeat_seconds,
                )
                if operation in done:
                    return operation.result()
                await self._update_recording_import_stage(
                    job_id=job_id,
                    stage=stage,
                    progress=progress,
                )
        except asyncio.CancelledError:
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)
            raise

    def _split_import_transcript_segments(
        self,
        text: str,
        *,
        duration_ms: int,
        max_characters: int = 120,
    ) -> list[dict[str, Any]]:
        normalized = " ".join(str(text or "").split()).strip()
        if not normalized:
            return []
        sentence_parts = [
            part.strip() for part in re.findall(r"[^。！？!?；;\n]+[。！？!?；;]?", normalized) if part.strip()
        ]
        chunks: list[str] = []
        for part in sentence_parts or [normalized]:
            remaining = part
            while len(remaining) > max_characters:
                split_at = max(
                    remaining.rfind("，", 0, max_characters + 1),
                    remaining.rfind(",", 0, max_characters + 1),
                    remaining.rfind(" ", 0, max_characters + 1),
                )
                if split_at < max_characters // 2:
                    split_at = max_characters
                includes_delimiter = remaining[split_at : split_at + 1] in {"，", ","}
                chunks.append(remaining[: split_at + int(includes_delimiter)].strip())
                remaining = remaining[split_at + int(includes_delimiter) :].strip()
            if remaining:
                chunks.append(remaining)

        total_weight = max(1, sum(len(chunk) for chunk in chunks))
        total_duration = max(0, int(duration_ms))
        consumed_weight = 0
        started_at_ms = 0
        segments: list[dict[str, Any]] = []
        for index, chunk in enumerate(chunks, start=1):
            consumed_weight += len(chunk)
            ended_at_ms = (
                total_duration
                if index == len(chunks)
                else max(started_at_ms, round(total_duration * consumed_weight / total_weight))
            )
            segments.append(
                {
                    "segment_id": f"import_seg_{index:04d}",
                    "text": chunk,
                    "normalized_text": chunk,
                    "start_ms": started_at_ms,
                    "end_ms": ended_at_ms,
                }
            )
            started_at_ms = ended_at_ms
        return segments

    async def _fail_recording_import_job(
        self,
        job: dict[str, Any],
        error: Exception,
    ) -> None:
        if self.v2_persistence is None:
            return
        if isinstance(error, asr_resource_guard.AsrResourceError):
            error_class = error.code
            message = f"{error.safe_message}原始录音已保留，请在资源恢复后手动重试。"
            retryable = False
        elif isinstance(error, self._FileAsrComponentMissing):
            error_class = "file_asr_component_missing"
            message = ("本地文件转写组件未安装或尚未就绪，" if legacy_funasr_visible() else MISSING_MODEL_MESSAGE) + "原始录音已保留。"
            retryable = False
        elif isinstance(error, subprocess.TimeoutExpired):
            error_class = "file_asr_timeout"
            message = "本地文件转写超时，原始录音已保留。"
            retryable = True
        elif isinstance(error, OSError):
            error_class = "file_import_io_error"
            message = "本地录音读取或写入失败，原始录音已保留。"
            retryable = True
        else:
            error_class = "file_import_processing_failed"
            message = "本地录音处理失败，原始录音已保留。"
            retryable = False
        now_ms = time.time_ns() // 1_000_000
        failed = await asyncio.to_thread(
            self.v2_persistence.fail_import_job,
            job_id=str(job["id"]),
            worker_id=self.import_worker_id,
            error_class=error_class,
            error_message=message,
            retryable=retryable,
            next_attempt_at_ms=now_ms + 1_000,
            now_ms=now_ms,
        )
        if failed is None:
            _log.warning(
                "meeting.recording_import.failure_not_persisted",
                import_job_id=job["id"],
                meeting_id=job["meeting_id"],
                error_class=error_class,
            )

    async def _recording_import_worker(self) -> None:
        if self.v2_persistence is None:
            return
        while not self.recording_import_stop_event.is_set():
            try:
                job = await asyncio.to_thread(
                    self.v2_persistence.claim_import_job,
                    worker_id=self.import_worker_id,
                    now_ms=time.time_ns() // 1_000_000,
                    lease_ms=self.import_lease_ms,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _log.error(
                    "meeting.recording_import.claim_failed",
                    error_class=type(exc).__name__,
                )
                await asyncio.sleep(0.25)
                continue
            if job is None:
                self.recording_import_wake_event.clear()
                try:
                    async with asyncio.timeout(0.25):
                        await self.recording_import_wake_event.wait()
                except TimeoutError:
                    pass
                continue
            try:
                await self._execute_recording_import_job(job)
            except asyncio.CancelledError:
                raise
            except self._ImportLeaseLost as exc:
                _log.warning(
                    "meeting.recording_import.lease_lost",
                    import_job_id=job["id"],
                    meeting_id=job["meeting_id"],
                    error_class=type(exc).__name__,
                )
            except Exception as exc:
                _log.error(
                    "meeting.recording_import.failed",
                    import_job_id=job["id"],
                    meeting_id=job["meeting_id"],
                    error_class=type(exc).__name__,
                )
                try:
                    await self._fail_recording_import_job(job, exc)
                except asyncio.CancelledError:
                    raise
                except Exception as persistence_exc:
                    _log.error(
                        "meeting.recording_import.failure_write_failed",
                        import_job_id=job["id"],
                        meeting_id=job["meeting_id"],
                        error_class=type(persistence_exc).__name__,
                    )

    def _record_audio_active(
        self,
        session_id: str,
        observation: dict[str, Any],
    ) -> None:
        self.audio_active_marks.setdefault(
            session_id,
            int(observation["monotonic_ns"]),
        )
