from __future__ import annotations

import asyncio
import os
import re
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import File, Form, Header, HTTPException, Response, UploadFile

from meeting_copilot_web_mvp import audio_assets, batch_transcribe

from ..repositories.errors import MeetingDeletedError
from ..repositories.import_receipts import ReceiptConflict, Upload, accept_import


def recording_suffix(filename: str | None) -> str:
    suffix = Path((filename or "").replace("\\", "/")).suffix.lower()
    if suffix not in {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".webm", ".mp4", ".wma", ".amr", ".mov", ".mkv"}:
        raise HTTPException(422, detail="不支持此音视频格式，请选择 WAV、MP3、M4A 等录音文件。")
    return suffix


class FileImportUploadMixin:
    async def import_v2_meeting_audio(
        self,
        response: Response,
        file: UploadFile = File(...),
        title: str = Form(""),
        defer_transcription: bool = Form(False),
        request_key: str | None = Header(None, alias="Idempotency-Key"),
    ) -> dict[str, Any]:
        """Persist an upload and enqueue the durable local import pipeline."""

        persistence, request_key = self._validate_upload_request(request_key)
        original_filename, meeting_id, session_dir, staged_path = self._prepare_audio_upload(file)
        source_audio_asset: dict[str, Any] | None = None
        meeting_created = False

        async def rollback_unqueued_import() -> None:
            await self._discard_unqueued_audio_upload(meeting_created, meeting_id, source_audio_asset)

        explicit_title, cleaned_title = self._normalize_audio_import_title(title, original_filename)

        try:
            source_audio_asset = await self._persist_uploaded_original(
                staged_path, file, meeting_id, original_filename,
            )
            if request_key:
                upload = Upload(meeting_id, cleaned_title, explicit_title, original_filename, source_audio_asset,
                                defer_transcription, time.time_ns() // 1_000_000)
                meeting, import_job, stored, replay = accept_import(persistence, request_key, upload)
                if replay:
                    await rollback_unqueued_import()
                    meeting_id, source_audio_asset = meeting["id"], stored
            else:
                meeting, now_ms = self._create_audio_import_meeting(
                    explicit_title, persistence, meeting_id, cleaned_title,
                )
                meeting_created = True
                import_job = self._enqueue_uploaded_audio(
                    persistence, meeting_id, source_audio_asset, original_filename, now_ms, defer_transcription,
                )
        except sqlite3.Error as exc:
            if request_key:
                # accept_import rolls the meeting and queue back in the same transaction.
                await rollback_unqueued_import()
            raise HTTPException(503, detail="本地会议记录暂时无法写入，请重试同一文件。") from exc
        except (MeetingDeletedError, ReceiptConflict) as exc:
            await rollback_unqueued_import()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except HTTPException:
            await rollback_unqueued_import()
            raise
        except (OSError, ValueError, KeyError) as exc:
            await rollback_unqueued_import()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            self._remove_staging_path(staged_path, session_dir)

        return await self._upload_response(response, meeting, meeting_id, source_audio_asset, import_job)

    @staticmethod
    def _remove_staging_path(staged_path, session_dir):
        staged_path.unlink(missing_ok=True)
        try:
            session_dir.rmdir()
        except OSError:
            # A successfully accepted upload still owns its directory.
            pass

    def _validate_upload_request(self, request_key):
        request_key = (request_key or "").strip()
        if len(request_key) > 240 or any(ord(c) < 32 for c in request_key):
            raise HTTPException(422, detail="invalid idempotency key")
        persistence = self._require_v2_persistence()
        if self.data_dir_path is None:
            raise HTTPException(status_code=503, detail="persistent data directory is unavailable")
        if not self._recording_import_runtime_ready():
            raise HTTPException(
                status_code=503,
                detail="durable recording import persistence is unavailable",
            )
        return persistence, request_key

    async def _upload_response(self, response, meeting, meeting_id, source_audio_asset, import_job):
        self.recording_import_wake_event.set()
        _, provider = await asyncio.to_thread(batch_transcribe.inspect_file_asr, self.data_dir_path)
        response.headers["Location"] = f"/v2/meetings/{meeting_id}/import-job"
        return {
            "meeting": meeting,
            "meeting_id": meeting_id,
            "source": "uploaded_file",
            "provider": provider,
            "source_audio": source_audio_asset,
            "import_job": self._public_import_job(import_job),
        }

    def _prepare_audio_upload(self, file):
        suffix = recording_suffix(file.filename)
        name = Path(file.filename.replace("\\", "/"))
        original_filename = name.stem[:255 - len(suffix)] + name.suffix
        meeting_id = "import_" + uuid.uuid4().hex[:20]
        session_dir = audio_assets.safe_audio_path(
            self.data_dir_path,
            Path("audio_assets") / meeting_id,
        )
        session_dir.mkdir(parents=True, exist_ok=True)
        staged_path = session_dir / f".uploading{suffix}"
        return original_filename, meeting_id, session_dir, staged_path

    async def _discard_unqueued_audio_upload(self, meeting_created, meeting_id, source_audio_asset):
        if meeting_created:
            deletion_job = await self._begin_deletion_fence(meeting_id)
            await self._complete_deletion_facts(deletion_job)
        elif source_audio_asset is not None:
            await asyncio.to_thread(
                audio_assets.delete_audio_asset,
                self.data_dir_path,
                source_audio_asset,
            )

    def _normalize_audio_import_title(self, title, original_filename):
        explicit_title = bool(str(title or "").strip())
        fallback_title = Path(original_filename).stem or "录音导入"
        cleaned_title = re.sub(
            r"[/\\\x00-\x1f\x7f]+",
            " ",
            str(title if explicit_title else fallback_title),
        )
        cleaned_title = " ".join(cleaned_title.split())[:200] or "录音导入"
        return explicit_title, cleaned_title

    async def _persist_uploaded_original(self, staged_path, file, meeting_id, original_filename):
        uploaded_bytes = 0
        with staged_path.open("wb") as uploaded_file:
            while chunk := await file.read(1024 * 1024):
                uploaded_bytes += len(chunk)
                if uploaded_bytes > 500 * 1024 * 1024:
                    raise HTTPException(
                        status_code=413,
                        detail="文件超过 500MB 限制，请缩短录音或分段导入",
                    )
                uploaded_file.write(chunk)
            uploaded_file.flush()
            os.fsync(uploaded_file.fileno())
        if uploaded_bytes <= 0:
            raise HTTPException(status_code=422, detail="录音文件为空")

        source_audio_asset = await asyncio.to_thread(
            audio_assets.persist_uploaded_audio_asset_from_path,
            data_dir=self.data_dir_path,
            session_id=meeting_id,
            source_type="imported_original",
            filename=original_filename,
            source_path=staged_path,
        )
        return source_audio_asset

    def _create_audio_import_meeting(self, explicit_title, persistence, meeting_id, cleaned_title):
        now_ms = time.time_ns() // 1_000_000
        title_source = "user" if explicit_title else "import"
        meeting = persistence.create_meeting(
            meeting_id=meeting_id,
            title=cleaned_title,
            title_source=title_source,
            now_ms=now_ms,
        )
        meeting = {**meeting, "title_source": title_source}
        return meeting, now_ms

    def _enqueue_uploaded_audio(
        self,
        persistence,
        meeting_id,
        source_audio_asset,
        original_filename,
        now_ms,
        defer_transcription,
    ):
        import_job = persistence.create_import_job(
            meeting_id=meeting_id,
            source_relative_path=str(source_audio_asset["relative_path"]),
            original_filename=original_filename,
            file_size_bytes=int(source_audio_asset["file_size_bytes"]),
            now_ms=now_ms,
            defer_transcription=defer_transcription,
        )
        return import_job
