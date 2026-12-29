from __future__ import annotations

import asyncio
import subprocess
import uuid
from pathlib import Path
from typing import Any

from fastapi import File, HTTPException, UploadFile

from meeting_copilot_web_mvp import asr_correct, audio_assets, batch_transcribe, llm_service
from meeting_copilot_web_mvp.asr_live_events import ASR_LIVE_SOURCE, ASR_LIVE_TRACE_KIND, build_asr_live_events
from meeting_copilot_web_mvp.asr_semantic_quality import (
    BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER,
)
from meeting_copilot_web_mvp.asr_semantic_quality import (
    evaluate_semantic_quality,
)
from meeting_copilot_web_mvp.transcript_normalizer import normalize as _normalize_text

from . import file_asr_profile, sherpa_batch_transcribe
from .app_constants import _log
from .file_import_upload import recording_suffix
from .live_history import _post_meeting_asr_profile


class FileSessionTranscriptionMixin:
    async def transcribe_file_session(self, file: UploadFile = File(...)) -> dict[str, Any]:
        """Upload, run the local file recognizer and persist a review session."""
        suffix = recording_suffix(file.filename)
        ready, provider = await asyncio.to_thread(batch_transcribe.inspect_file_asr, self.data_dir_path)
        if not ready:
            message = (sherpa_batch_transcribe.MISSING_MODEL_MESSAGE
                       if provider == sherpa_batch_transcribe.PROVIDER else "file conversion unavailable")
            raise HTTPException(status_code=422, detail=message)
        import tempfile

        fd, tmp_path = tempfile.mkstemp(suffix=suffix)
        import os as _os

        _os.close(fd)
        tmp = Path(tmp_path)
        session_id = "file_" + uuid.uuid4().hex[:12]
        audio_asset: dict[str, Any] | None = None
        try:
            asr_report, raw_text, audio_asset = await self._transcribe_uploaded_audio(
                tmp, file, _os, audio_asset, session_id
            )
        except HTTPException:
            raise
        except RuntimeError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except subprocess.TimeoutExpired:
            raise HTTPException(
                status_code=408,
                detail="录音文件识别超时（超过180秒），请尝试较短的录音或分段导入",
            )
        finally:
            tmp.unlink(missing_ok=True)
        # Multi-level accuracy: L2 LLM correction (if configured) -> L3 normalizer
        corrected_text, correction_degraded, budget_error = self._correct_uploaded_transcript(raw_text, session_id)
        return self._complete_file_transcript(
            corrected_text,
            asr_report,
            session_id,
            audio_asset,
            budget_error,
            raw_text,
            correction_degraded,
        )

    async def _transcribe_uploaded_audio(self, tmp, file, _os, audio_asset, session_id):
        uploaded_bytes = 0
        with tmp.open("wb") as uploaded_file:
            while chunk := await file.read(1024 * 1024):
                uploaded_bytes += len(chunk)
                if uploaded_bytes > 500 * 1024 * 1024:
                    raise HTTPException(
                        status_code=413,
                        detail="文件超过 500MB 限制，请缩短录音或分段导入",
                    )
                uploaded_file.write(chunk)
            uploaded_file.flush()
            _os.fsync(uploaded_file.fileno())
        with file_asr_profile.workspace(self.data_dir_path):
            asr_report = await asyncio.to_thread(batch_transcribe.transcribe_file_report, tmp)
        raw_text = str(asr_report.get("text") or "")
        if self.data_dir_path is not None:
            audio_asset = audio_assets.persist_uploaded_audio_asset_from_path(
                data_dir=self.data_dir_path,
                session_id=session_id,
                source_type="uploaded_file",
                filename=file.filename or "recording",
                source_path=tmp,
            )
        return asr_report, raw_text, audio_asset

    def _correct_uploaded_transcript(self, raw_text, session_id):
        llm_cfg = llm_service.LlmConfig.from_env()
        corrected_text = raw_text
        correction_degraded = False
        budget_error: HTTPException | None = None
        if llm_cfg is not None:
            try:
                self._enforce_llm_budget(
                    session_id,
                    purpose="file_transcript_correction",
                    config=llm_cfg,
                )
            except HTTPException as exc:
                budget_error = exc
            else:
                corrected_text, usage, correction_degraded = asr_correct.correct_transcript(raw_text, llm_cfg)
                self._record_llm_usage(
                    session_id,
                    purpose="file_transcript_correction",
                    config=llm_cfg,
                    usage=usage,
                )
        return corrected_text, correction_degraded, budget_error

    def _store_file_transcript(self, text, session_id, post_meeting_asr_profile, audio_asset, live_events, provider):
        semantic_quality = (
            evaluate_semantic_quality(text)
            if text.strip()
            else {
                "schema_version": "asr_semantic_quality.v1",
                "policy_version": "general_chinese_technical_meeting.v3",
                "status": "not_evaluated",
                "blocker": None,
                "matched_entities": [],
                "matched_entity_groups": [],
                "missing_entity_groups": [],
                "technical_entity_hit_count": 0,
                "technical_group_hit_count": 0,
                "gibberish_score": 0.0,
                "latin_token_count": 0,
                "unknown_latin_token_count": 0,
                "unknown_latin_tokens": [],
                "mixed_language_fragmentation_score": 0.0,
                "quality_failure_reasons": [],
                "reason": "transcript_empty",
            }
        )
        degradation_reasons = []
        if semantic_quality.get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER:
            degradation_reasons.append(ASR_SEMANTIC_QUALITY_BLOCKER)
        self.asr_live_repo.create(
            {
                "session_id": session_id,
                "provider": provider,
                "provider_mode": "real",
                "is_mock": False,
                "asr_fallback_used": False,
                "degradation_reasons": degradation_reasons,
                "asr_semantic_quality": semantic_quality,
                "post_meeting_asr_profile": post_meeting_asr_profile,
                "audio_source": "uploaded_file",
                "input_source": "uploaded_file",
                **({"audio": audio_asset} if audio_asset is not None else {}),
                "source": ASR_LIVE_SOURCE,
                "trace_kind": ASR_LIVE_TRACE_KIND,
                "events": live_events,
            }
        )

    def _complete_file_transcript(
        self,
        corrected_text,
        asr_report,
        session_id,
        audio_asset,
        budget_error,
        raw_text,
        correction_degraded,
    ):
        text = _normalize_text(corrected_text)
        post_meeting_asr_profile = _post_meeting_asr_profile(asr_report)
        provider = asr_report.get("provider") or "local_funasr_batch"
        live_events = build_asr_live_events(
            session_id=session_id,
            provider=provider,
            streaming_events=[
                {
                    "event_type": "final",
                    "segment_id": "file_seg_001",
                    "text": text,
                    "start_ms": 0,
                    "end_ms": 0,
                    "received_at_ms": 0,
                    "confidence": 0.9,
                }
            ],
            is_mock=False,
        )
        try:
            self._store_file_transcript(text, session_id, post_meeting_asr_profile, audio_asset, live_events, provider)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        _log.info("transcribe.file.session", session_id=session_id, chars=len(text), events=len(live_events))
        if budget_error is not None:
            detail = (
                dict(budget_error.detail)
                if isinstance(budget_error.detail, dict)
                else {
                    "error": "llm_budget_exceeded",
                    "message": str(budget_error.detail),
                }
            )
            detail["preservedSessionId"] = session_id
            detail["asrPreserved"] = True
            raise HTTPException(status_code=budget_error.status_code, detail=detail)
        return {
            "session_id": session_id,
            "provider": provider,
            "transcript": text,
            "raw_transcript": raw_text,
            "corrected": corrected_text != raw_text,
            "correction_degraded": correction_degraded,
            "post_meeting_asr_profile": post_meeting_asr_profile,
            "event_count": len(live_events),
        }
