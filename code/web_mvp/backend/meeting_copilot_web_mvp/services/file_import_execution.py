from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from meeting_copilot_web_mvp import asr_refiner, asr_resource_guard, audio_assets, batch_transcribe
from meeting_copilot_web_mvp.asr_live_events import ASR_LIVE_SOURCE, ASR_LIVE_TRACE_KIND, build_asr_live_events
from meeting_copilot_web_mvp.asr_semantic_quality import (
    BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER,
)
from meeting_copilot_web_mvp.asr_semantic_quality import (
    evaluate_semantic_quality,
)
from meeting_copilot_web_mvp.transcript_normalizer import normalize as _normalize_text

from . import file_asr_profile, sherpa_batch_transcribe
from .live_history import _post_meeting_asr_profile


class FileImportExecutionMixin:
    def _upsert_import_asr_live_record(
        self,
        *,
        meeting_id: str,
        transcript_segments: list[dict[str, Any]],
        asr_report: dict[str, Any],
        audio_asset: dict[str, Any],
    ) -> None:
        normalized_text, provider, live_events = self._import_asr_timeline(
            transcript_segments,
            asr_report,
            meeting_id,
        )
        semantic_quality = (
            evaluate_semantic_quality(normalized_text)
            if normalized_text
            else {
                "status": "not_evaluated",
                "blocker": None,
                "quality_failure_reasons": ["transcript_empty"],
            }
        )
        record = {
            "session_id": meeting_id,
            "provider": provider,
            "provider_mode": "real",
            "is_mock": False,
            "asr_fallback_used": False,
            "degradation_reasons": (
                [ASR_SEMANTIC_QUALITY_BLOCKER]
                if semantic_quality.get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER
                else []
            ),
            "asr_semantic_quality": semantic_quality,
            "post_meeting_asr_profile": _post_meeting_asr_profile(asr_report),
            "audio_source": "uploaded_file",
            "input_source": "uploaded_file",
            "audio": audio_asset,
            "source": ASR_LIVE_SOURCE,
            "trace_kind": ASR_LIVE_TRACE_KIND,
            "events": live_events,
        }
        try:
            existing = self.asr_live_repo.get(meeting_id)
        except KeyError:
            self.asr_live_repo.create(record)
        else:
            self.asr_live_repo.replace({**existing, **record})

    def _import_asr_timeline(self, transcript_segments, asr_report, meeting_id):
        streaming_events = [
            {
                "event_type": "final",
                "segment_id": segment["segment_id"],
                "text": segment["normalized_text"],
                "start_ms": segment["start_ms"],
                "end_ms": segment["end_ms"],
                "received_at_ms": 0,
                "confidence": 0.9,
            }
            for segment in transcript_segments
        ]
        normalized_text = "".join(str(segment["normalized_text"]) for segment in transcript_segments)
        provider = str((asr_report.get("raw") or {}).get("provider") or "local_funasr_batch")
        live_events = build_asr_live_events(
            session_id=meeting_id,
            provider=provider,
            streaming_events=streaming_events,
            is_mock=False,
        )
        return normalized_text, provider, live_events

    async def _execute_recording_import_job(self, job: dict[str, Any]) -> None:
        with file_asr_profile.workspace(self.data_dir_path):
            await self._execute_in_workspace(job)

    async def _execute_in_workspace(self, job: dict[str, Any]) -> None:
        if self.v2_persistence is None or self.data_dir_path is None:
            raise RuntimeError("recording import runtime requires persistent storage")
        job_id = str(job["id"])
        meeting_id = str(job["meeting_id"])
        manual_recovery = self.import_manual_recoveries.pop(job_id, None) is not None
        source_path = audio_assets.safe_audio_path(
            self.data_dir_path,
            str(job["source_relative_path"]),
        )
        canonical_path: Path | None = None
        try:
            batch_available = await self._prepare_file_import_asr(job_id, source_path, job)
            if batch_available:
                asr_report = await self._transcribe_batch_import(job_id, source_path)
            else:
                canonical_path = await self._normalize_resident_import(job_id, source_path)
                asr_report = await self._transcribe_resident_import(job_id, canonical_path, manual_recovery)
            raw_text = str(asr_report.get("text") or "").strip()
            normalized_text = _normalize_text(raw_text)
            canonical_path = Path(str(asr_report.get("normalized_audio_path") or source_path))
            if not canonical_path.exists():
                canonical_path = await self._normalize_missing_import_wav(job_id, source_path)
            managed_root = self.data_dir_path.resolve()
            canonical_path = canonical_path.resolve()
            segments = await self._register_imported_wav_and_transcript(
                managed_root,
                canonical_path,
                meeting_id,
                job,
                normalized_text,
                asr_report,
            )

            await self._commit_and_complete_file_import(job_id, segments, meeting_id)
        finally:
            playback_path = audio_assets.safe_audio_path(
                self.data_dir_path,
                f"audio_assets/{meeting_id}/audio.wav",
            )
            if canonical_path is not None and canonical_path not in {source_path, playback_path}:
                canonical_path.unlink(missing_ok=True)

    async def _prepare_file_import_asr(self, job_id, source_path, job):
        await self._update_recording_import_stage(
            job_id=job_id,
            stage="reading",
            progress=5,
        )
        source_size = await asyncio.to_thread(lambda: source_path.stat().st_size)
        if source_size <= 0 or source_size != int(job["file_size_bytes"]):
            raise ValueError("managed import source is missing, empty, or incomplete")
        batch_available, provider = await asyncio.to_thread(batch_transcribe.inspect_file_asr, self.data_dir_path)
        if not batch_available and (
            provider == sherpa_batch_transcribe.PROVIDER or asr_refiner.refinement_capability().get("status") != "ready"
        ):
            raise self._FileAsrComponentMissing("local file ASR component is unavailable")

        await self._update_recording_import_stage(
            job_id=job_id,
            stage="normalizing",
            progress=20,
        )
        return batch_available

    async def _transcribe_batch_import(self, job_id, source_path):
        asr_report = await self._run_import_blocking_stage(
            job_id=job_id,
            stage="transcribing",
            progress=40,
            function=batch_transcribe.transcribe_file_report,
            args=(source_path,),
            kwargs={"preserve_preprocessed": True},
        )
        return asr_report

    async def _normalize_resident_import(self, job_id, source_path):
        asr_resource_guard.check_capacity(
            asr_resource_guard.WARM_INFERENCE_PROFILE
            if asr_refiner.refiner_worker_status().get("process_ready") is True
            else asr_resource_guard.COLD_LOAD_PROFILE
        )
        canonical_path = await self._run_import_blocking_stage(
            job_id=job_id,
            stage="normalizing",
            progress=20,
            function=batch_transcribe.ensure_wav_16k_mono,
            args=(source_path,),
        )
        return canonical_path

    async def _transcribe_resident_import(self, job_id, canonical_path, manual_recovery):
        refinement = await self._run_import_blocking_stage(
            job_id=job_id,
            stage="transcribing",
            progress=40,
            function=asr_refiner.refine_wav_file,
            args=(canonical_path,),
            kwargs={
                "timeout_s": 180.0,
                **({"retry_failed": True} if manual_recovery else {}),
            },
        )
        if not refinement.authoritative:
            if refinement.reason in asr_resource_guard.RESOURCE_ERROR_CODES:
                raise asr_resource_guard.AsrResourceError(refinement.reason)
            raise RuntimeError(f"local offline file refinement failed: {refinement.status}:{refinement.reason or ''}")
        asr_report = {
            "text": refinement.text,
            "normalized_audio_path": str(canonical_path),
            "raw": {
                "provider": "local_funasr_offline",
                "mode": "resident_file_fallback",
                "model_id": refinement.model_id,
            },
            "batch": {
                "batch_mode": "resident_file_fallback",
                "safe_to_download_models": False,
                "safe_to_call_remote_asr": False,
                "safe_to_call_llm": False,
            },
        }
        return asr_report

    async def _normalize_missing_import_wav(self, job_id, source_path):
        canonical_path = await self._run_import_blocking_stage(
            job_id=job_id,
            stage="transcribing",
            progress=55,
            function=batch_transcribe.ensure_wav_16k_mono,
            args=(source_path,),
        )
        return canonical_path

    async def _register_imported_wav_and_transcript(
        self,
        managed_root,
        canonical_path,
        meeting_id,
        job,
        normalized_text,
        asr_report,
    ):
        if managed_root != canonical_path and managed_root not in canonical_path.parents:
            raise ValueError("normalized import audio escaped the managed data directory")
        if canonical_path.suffix.lower() != ".wav":
            raise ValueError("imported audio could not be normalized to WAV")

        audio_asset = await asyncio.to_thread(
            audio_assets.persist_imported_wav_asset_from_path,
            data_dir=self.data_dir_path,
            session_id=meeting_id,
            source_path=canonical_path,
            original_filename=str(job["original_filename"]),
        )
        meeting = self.v2_persistence.get_meeting(meeting_id)
        await asyncio.to_thread(
            self.v2_persistence.register_imported_recording,
            meeting_id=meeting_id,
            source_type="imported_file",
            relative_path=str(audio_asset["relative_path"]),
            sha256=str(audio_asset["sha256"]),
            sample_rate_hz=int(audio_asset["sample_rate_hz"] or 0),
            sample_count=int(
                round(int(audio_asset["duration_ms"] or 0) * int(audio_asset["sample_rate_hz"] or 0) / 1_000)
            ),
            duration_ms=int(audio_asset["duration_ms"] or 0),
            file_size_bytes=int(audio_asset["file_size_bytes"] or 0),
            started_at_ms=int(meeting.get("started_at_ms") or time.time_ns() // 1_000_000),
            now_ms=time.time_ns() // 1_000_000,
        )
        segments = self._timed_segments(asr_report, normalized_text, int(audio_asset["duration_ms"] or 0))
        await asyncio.to_thread(
            self._upsert_import_asr_live_record,
            meeting_id=meeting_id,
            transcript_segments=segments,
            asr_report=asr_report,
            audio_asset=audio_asset,
        )
        return segments

    def _timed_segments(self, report, text, duration_ms):
        if report.get("provider") != sherpa_batch_transcribe.PROVIDER:
            return self._split_import_transcript_segments(text, duration_ms=duration_ms)
        result = []
        for block in report["segments"]:
            start = block["start_ms"]
            for part in self._split_import_transcript_segments(
                _normalize_text(block["text"]), duration_ms=block["end_ms"] - start,
            ):
                part["segment_id"] = f"import_seg_{len(result) + 1:04d}"
                part["start_ms"] += start
                part["end_ms"] += start
                result.append(part)
        return result

    async def _commit_and_complete_file_import(self, job_id, transcript_segments, meeting_id):
        await self._update_recording_import_stage(
            job_id=job_id,
            stage="correcting",
            progress=70,
        )
        for transcript_segment in transcript_segments:
            self._commit_v2_final(
                meeting_id,
                {
                    **transcript_segment,
                    "received_at_ms": time.time_ns() // 1_000_000,
                    "source_track": "uploaded_file",
                },
            )
        await asyncio.to_thread(
            self.v2_persistence.end_meeting,
            meeting_id=meeting_id,
            now_ms=time.time_ns() // 1_000_000,
            correlation_id=meeting_id,
        )
        executor = getattr(self.app.state, "v2_executor", None)
        if executor is not None:
            executor.wake()
        await self._update_recording_import_stage(
            job_id=job_id,
            stage="reviewing",
            progress=90,
        )
        completed = await asyncio.to_thread(
            self.v2_persistence.complete_import_job,
            job_id=job_id,
            worker_id=self.import_worker_id,
            now_ms=time.time_ns() // 1_000_000,
        )
        if completed is None:
            raise self._ImportLeaseLost(f"recording import lease was lost: {job_id}")
