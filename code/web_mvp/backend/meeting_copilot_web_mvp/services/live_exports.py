from __future__ import annotations

import re
import time
from dataclasses import replace
from typing import Any

from fastapi import HTTPException

from meeting_copilot_web_mvp import llm_service, realtime_transcript_correction
from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded

from ..schemas.sessions import CreateLlmExecutionRunsRequest
from .derivation_policy import _ensure_enabled_llm_allowed, _ensure_llm_provider_allowed_for_derivation
from .execution_previews import _format_mmss
from .review_source import generation_record, publish_direct_result


class LiveExportsMixin:
    def _post_meeting_provider_config(
        self, config: llm_service.LlmConfig, deadline_at_ms: int | None
    ) -> llm_service.LlmConfig:
        if deadline_at_ms is None:
            return config
        remaining = (deadline_at_ms - time.time_ns() // 1_000_000) / 1000
        if remaining <= 0:
            raise IntelligenceDeadlineExceeded("post-meeting deadline before provider request")
        return replace(config, timeout_seconds=min(config.timeout_seconds, remaining))

    def _transcript_text_from_record(self, record: dict[str, Any]) -> str:
        return " ".join(
            str((e.get("payload") or {}).get("normalized_text") or (e.get("payload") or {}).get("text", ""))
            for e in realtime_transcript_correction.effective_final_events(record)
        )

    def _transcript_export_text_from_record(self, record: dict[str, Any]) -> str:
        lines: list[str] = []
        for event in realtime_transcript_correction.effective_final_events(record):
            payload = event.get("payload") or {}
            text = str(payload.get("normalized_text") or payload.get("text") or "").strip()
            if not text:
                continue
            start_ms = int(payload.get("start_ms") or event.get("start_ms") or 0)
            lines.append(f"[{_format_mmss(start_ms)}] {text}")
        return "\n".join(lines)

    def _attachment_headers(self, session_id: str, suffix: str) -> dict[str, str]:
        safe_session_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", session_id).strip("._") or "meeting"
        return {"Content-Disposition": f'attachment; filename="{safe_session_id}.{suffix}"'}

    def _asr_live_session_minutes_json_response(
        self,
        session_id: str,
        payload: CreateLlmExecutionRunsRequest,
        *,
        allow_non_acceptance_execution: bool,
        execution_boundary: str,
    ) -> dict[str, Any]:
        record, source_hash = generation_record(self, session_id, payload.mode)
        if payload.mode != "enabled":
            raise HTTPException(status_code=422, detail=f"unsupported minutes mode: {payload.mode}")
        _ensure_enabled_llm_allowed(
            record,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        config = llm_service.LlmConfig.from_env()
        if config is None:
            raise HTTPException(status_code=422, detail="LLM execution enabled but LLM_GATEWAY_* not configured")
        _ensure_llm_provider_allowed_for_derivation(
            config,
            allow_non_acceptance_execution=allow_non_acceptance_execution,
        )
        llm_provider = llm_service.provider_metadata(config)
        self._enforce_llm_budget(session_id, purpose="minutes_json", config=config)
        markdown, parsed, usage, degraded = llm_service.build_minutes_artifact(
            self._transcript_text_from_record(record),
            config,
        )
        self._record_llm_usage(
            session_id,
            purpose="minutes_json",
            config=config,
            usage=usage,
        )
        minutes = dict(record.get("minutes") or {})
        minutes.update(
            {
                "minutes_md": markdown,
                "minutes_json": parsed,
                "llm_usage": usage,
                "degraded": degraded,
                "minutes_json_llm_usage": usage,
                "minutes_json_degraded": degraded,
            }
        )
        if markdown.strip():
            publish_direct_result(self, record, source_hash, minutes=minutes)
        return {
            "session_id": session_id,
            "execution_boundary": execution_boundary,
            "minutes_md": markdown,
            "minutes": parsed,
            "llm_provider": llm_provider,
            "llm_usage": usage,
            "degraded": degraded,
        }
