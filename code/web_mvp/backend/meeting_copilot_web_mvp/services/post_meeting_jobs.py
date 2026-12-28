from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import asr_stream, audio_assets, llm_service
from meeting_copilot_web_mvp.post_meeting_failures import (
    permanent_post_meeting_failure,
    post_meeting_provider_failure,
)

from ..schemas.sessions import CreateLlmExecutionRunsRequest
from .correction_audit import ProviderRuntimeNotConfiguredDeferred


class PostMeetingJobsMixin:
    def _post_meeting_input_quality(self, job: dict[str, Any]) -> dict[str, Any]:
        # Re-read coverage on every attempt. Only the first attempt waits for
        # optional correction, leaving at least half its remaining time for generation.
        wait_seconds = 8.0 if int(job.get("attempts") or 1) == 1 else 0.0
        deadline_at_ms = job.get("deadline_at_ms")
        if deadline_at_ms is not None:
            remaining_seconds = max(0, int(deadline_at_ms) - time.time_ns() // 1_000_000) / 1000
            wait_seconds = min(wait_seconds, remaining_seconds / 2)
        return self._wait_for_v2_correction_jobs(str(job["meeting_id"]), timeout_seconds=wait_seconds)

    def _prepare_review_generation(self, job):
        # Readiness probes may run before a worker has acquired a durable claim.
        if not job.get("lease_owner") and llm_service.LlmConfig.from_env() is None:
            raise ProviderRuntimeNotConfiguredDeferred()
        if self.v2_persistence.has_authored_transcript(job["meeting_id"]):
            quality = {"correction_degraded": False}
        else:
            quality = self._post_meeting_input_quality(job)
        source = self.v2_persistence.capture_generation_source(job)
        if source["authored"]:
            quality = {"correction_degraded": False}
        return quality, source

    def _run_v2_minutes_job(self, job: dict[str, Any]) -> dict[str, Any]:
        if self.v2_persistence is None:
            raise RuntimeError("V2 persistence is unavailable")
        quality_gate, source = self._prepare_review_generation(job)
        try:
            result = self._asr_live_session_minutes_response(
                str(job["meeting_id"]),
                CreateLlmExecutionRunsRequest(mode="enabled"),
                allow_non_acceptance_execution=False,
                execution_boundary="durable_post_meeting_job",
                persist_result=False,
                deadline_at_ms=job.get("deadline_at_ms"),
                review_source=source,
            )
        except (llm_service.LlmProviderHttpError, llm_service.LlmProviderTransportError) as exc:
            raise post_meeting_provider_failure(exc) from None
        except HTTPException as exc:
            if exc.status_code in {422, 503} and llm_service.LlmConfig.from_env() is None:
                raise ProviderRuntimeNotConfiguredDeferred() from None
            permanent = permanent_post_meeting_failure(exc)
            if permanent is not None:
                raise permanent from None
            raise
        markdown = str(result.get("minutes_md") or "").strip()
        if not markdown:
            raise RuntimeError("minutes job returned empty markdown")
        artifact = self.v2_persistence.save_minutes(
            meeting_id=str(job["meeting_id"]),
            job_id=str(job["id"]),
            markdown=markdown,
            structured=(dict(result["minutes"]) if isinstance(result.get("minutes"), dict) else None),
            degraded=bool(result.get("degraded")) or bool(quality_gate["correction_degraded"]),
            now_ms=time.time_ns() // 1_000_000,
            expected_transcript_hash=source["hash"],
            expected_transcript_revision=source["revision"],
            expected_claim=job,
            legacy_minutes={
                "minutes_md": markdown,
                "minutes_json": result.get("minutes"),
                "llm_usage": result.get("llm_usage"),
                "degraded": bool(result.get("degraded")),
            },
        )
        return {
            **result,
            "correction_degraded": bool(quality_gate["correction_degraded"]),
            "correction_degraded_reason": quality_gate.get("reason"),
            "v2_minutes": artifact,
        }

    def _run_v2_approach_job(self, job: dict[str, Any]) -> dict[str, Any]:
        if self.v2_persistence is None:
            raise RuntimeError("V2 persistence is unavailable")
        quality_gate, source = self._prepare_review_generation(job)
        try:
            result = self._asr_live_session_approach_cards_response(
                str(job["meeting_id"]),
                CreateLlmExecutionRunsRequest(mode="enabled"),
                allow_non_acceptance_execution=False,
                execution_boundary="durable_post_meeting_job",
                persist_result=False,
                deadline_at_ms=job.get("deadline_at_ms"),
                review_source=source,
            )
        except (llm_service.LlmProviderHttpError, llm_service.LlmProviderTransportError) as exc:
            raise post_meeting_provider_failure(exc) from None
        except HTTPException as exc:
            if exc.status_code in {422, 503} and llm_service.LlmConfig.from_env() is None:
                raise ProviderRuntimeNotConfiguredDeferred() from None
            permanent = permanent_post_meeting_failure(exc)
            if permanent is not None:
                raise permanent from None
            raise
        artifact = self.v2_persistence.save_approach_cards(
            meeting_id=str(job["meeting_id"]),
            job_id=str(job["id"]),
            cards=[dict(card) for card in result.get("approach_cards") or []],
            degraded=bool(result.get("degraded")) or bool(quality_gate["correction_degraded"]),
            now_ms=time.time_ns() // 1_000_000,
            expected_transcript_hash=source["hash"],
            expected_transcript_revision=source["revision"],
            expected_claim=job,
            legacy_cards=[dict(card) for card in result.get("approach_cards") or []],
        )
        return {
            **result,
            "correction_degraded": bool(quality_gate["correction_degraded"]),
            "correction_degraded_reason": quality_gate.get("reason"),
            "v2_approach": artifact,
        }

    def _run_v2_index_job(self, job: dict[str, Any]) -> dict[str, Any]:
        if self.v2_persistence is None:
            raise RuntimeError("V2 persistence is unavailable")
        quality_gate = self._wait_for_v2_correction_jobs(str(job["meeting_id"]))
        source = self.v2_persistence.capture_review_source(str(job["meeting_id"]))
        indexed = self.v2_persistence.rebuild_search_document(
            meeting_id=str(job["meeting_id"]),
            job_id=str(job["id"]),
            now_ms=time.time_ns() // 1_000_000,
            expected_claim=job,
            expected_transcript_hash=source["hash"],
            expected_transcript_revision=source["revision"],
        )
        return {
            **indexed,
            "correction_degraded": bool(quality_gate["correction_degraded"]),
            "correction_degraded_reason": quality_gate.get("reason"),
        }

    def _dispatch_v2_post_job(self, lane: str, job: dict[str, Any]) -> Any:
        return self.app.state.v2_post_job_handler_impls[lane](job)

    def _execute_v2_deletion_job(self, job: dict[str, Any]) -> dict[str, Any]:
        if self.v2_persistence is None:
            raise RuntimeError("V2 persistence is unavailable")
        running = self.v2_persistence.mark_deletion_running(
            job_id=str(job["id"]),
            now_ms=time.time_ns() // 1_000_000,
        )
        try:
            meeting_id = str(running["meeting_id"])
            with self._recording_asset_lock(meeting_id):
                if self.data_dir_path is not None:
                    audio_assets.delete_audio_asset(
                        self.data_dir_path,
                        {"relative_path": f"audio_assets/{meeting_id}/audio.wav"},
                    )
                try:
                    self.asr_live_repo.delete(meeting_id)
                except KeyError:
                    pass
                try:
                    self.repo.delete(meeting_id)
                except KeyError:
                    pass
                if self.meeting_preparation_store is not None:
                    self.meeting_preparation_store.delete(meeting_id)
                asr_stream.clear_session_hotwords(meeting_id)
                return self.v2_persistence.complete_deletion_and_purge(
                    job_id=str(job["id"]),
                    now_ms=time.time_ns() // 1_000_000,
                )
        except BaseException as exc:
            self.v2_persistence.fail_deletion_job(
                job_id=str(job["id"]),
                error_class=type(exc).__name__,
                now_ms=time.time_ns() // 1_000_000,
            )
            raise

    def _run_recording_export(self, job: dict[str, Any]) -> dict[str, Any]:
        if self.v2_persistence is None or self.data_dir_path is None:
            raise RuntimeError("recording export storage is unavailable")
        recording = self.v2_persistence.get_recording_session(
            str(job["meeting_id"]),
            track=str(job["track"]),
            epoch=int(job["epoch"]),
        )
        chunks = [
            chunk
            for chunk in self.v2_persistence.list_audio_chunks(str(job["meeting_id"]))
            if chunk["track"] == job["track"] and int(chunk["epoch"]) == int(job["epoch"])
        ]
        layout = audio_assets.resolve_realtime_recording_layout(
            recording=recording, chunks=chunks, data_dir=self.data_dir_path
        )
        with self._recording_asset_lock(str(job["meeting_id"])):
            metadata = audio_assets.assemble_realtime_wav_asset(
                data_dir=self.data_dir_path,
                session_id=str(job["meeting_id"]),
                source_type=str(recording["source_type"]),
                sample_rate_hz=int(recording["sample_rate_hz"]),
                expected_chunk_count=int(job["input_chunk_count"]),
                expected_sample_count=int(job["input_sample_count"]),
                expected_journal_sha256=str(job["input_journal_sha256"]),
                track_id=layout["track_id"],
                epoch=int(job["epoch"]),
                started_at_ms=int(recording["started_at_ms"]),
            )
        with self._recording_asset_lock(str(job["meeting_id"])):
            newer_active_capture = any(
                item["meeting_id"] == job["meeting_id"]
                and item["track"] == job["track"]
                and int(item["epoch"]) > int(job["epoch"])
                for item in self.v2_persistence.list_active_recording_sessions()
            )

            def update_latest_audio(existing: dict[str, Any]) -> dict[str, Any]:
                latest_audio = existing.get("audio") or {}
                if str(latest_audio.get("track_id") or "microphone") == str(job["track"]) and int(
                    latest_audio.get("epoch") or 0
                ) > int(job["epoch"]):
                    return existing
                return {**existing, "audio": metadata}

            try:
                if not newer_active_capture:
                    self.asr_live_repo.update(str(job["meeting_id"]), update_latest_audio)
            except KeyError:
                pass
        return metadata
