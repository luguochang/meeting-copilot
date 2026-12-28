from __future__ import annotations

from typing import Any

from meeting_copilot_web_mvp import asr_stream
from meeting_copilot_web_mvp.asr_live_events import asr_event_source_metadata
from meeting_copilot_web_mvp.asr_semantic_quality import (
    BLOCKER as ASR_SEMANTIC_QUALITY_BLOCKER,
)
from meeting_copilot_web_mvp.asr_semantic_quality import (
    evaluate_semantic_quality,
)
from meeting_copilot_web_mvp.canonical_transcript import project_canonical_transcript

from .app_constants import _NON_BLOCKING_ASR_RESOURCE_POLICY_REASONS, ASR_SEMANTIC_QUALITY_FORMAL_INPUT_SOURCES


def _asr_live_session_summary(record: dict[str, Any]) -> dict[str, Any]:
    events = list(record.get("events") or [])
    final_events = [event for event in events if event.get("event_type") == "transcript_final"]
    candidate_events = [event for event in events if event.get("event_type") == "suggestion_candidate_event"]
    at_values: list[int] = []
    for event in events:
        value = event.get("at_ms", 0)
        if isinstance(value, int):
            at_values.append(value)
        elif str(value).isdigit():
            at_values.append(int(value))
    event_source = _asr_live_event_source_metadata(record)
    derivation_projection = _asr_live_formal_derivation_projection(
        record,
        event_source,
    )
    canonical_transcript = project_canonical_transcript(
        session_id=str(record.get("session_id", "")),
        events=events,
    )
    has_transcript = bool(str(canonical_transcript.get("full_text") or "").strip())
    has_audio = bool((record.get("audio") or {}).get("saved"))
    is_mock = bool(event_source.get("is_mock"))
    created_at_ms = int(record.get("created_at_epoch_ms") or 0)
    last_activity_at_ms = int(record.get("last_activity_at_epoch_ms") or created_at_ms or 0)
    return {
        "session_id": str(record.get("session_id", "")),
        "provider": str(record.get("provider", "")),
        "event_source": event_source,
        "is_mock": is_mock,
        "provider_mode": str(record.get("provider_mode") or ("mock" if event_source.get("is_mock") else "real")),
        "asr_fallback_used": bool(record.get("asr_fallback_used", False)),
        "degradation_reasons": list(event_source.get("degradation_reasons") or []),
        "source": str(record.get("source", "")),
        "trace_kind": str(record.get("trace_kind", "")),
        "event_count": len(events),
        "final_count": len(final_events),
        "suggestion_candidate_count": len(candidate_events),
        "suggestion_card_count": len(derivation_projection["suggestion_cards"]),
        "approach_card_count": len(derivation_projection["approach_cards"]),
        "stored_suggestion_card_count": derivation_projection["stored_formal_derivation_counts"]["suggestion_cards"],
        "stored_approach_card_count": derivation_projection["stored_formal_derivation_counts"]["approach_cards"],
        "stored_has_minutes": bool(derivation_projection["stored_formal_derivation_counts"]["minutes"]),
        "has_minutes": _minutes_record_has_content(derivation_projection["minutes"]),
        "formal_derivation_status": derivation_projection["formal_derivation_status"],
        "has_transcript": has_transcript,
        "has_audio": has_audio,
        "recoverable": not is_mock and (has_transcript or has_audio),
        "created_at_ms": created_at_ms,
        "last_activity_at_ms": last_activity_at_ms,
        "duration_ms": max(at_values) if at_values else 0,
    }


def _asr_live_formal_derivation_projection(
    record: dict[str, Any],
    event_source: dict[str, Any],
) -> dict[str, Any]:
    suggestion_cards = list(record.get("suggestion_cards") or [])
    approach_cards = list(record.get("approach_cards") or [])
    minutes = dict(record.get("minutes") or {})
    quality_blocked = _formal_derivation_quality_blocked(event_source)
    return {
        "formal_derivation_status": ("suppressed_by_asr_semantic_quality" if quality_blocked else "available"),
        "suggestion_cards": [] if quality_blocked else suggestion_cards,
        "approach_cards": [] if quality_blocked else approach_cards,
        "minutes": {} if quality_blocked else minutes,
        "stored_formal_derivation_counts": {
            "suggestion_cards": len(suggestion_cards),
            "approach_cards": len(approach_cards),
            "minutes": 1 if _minutes_record_has_content(minutes) else 0,
        },
    }


def _minutes_record_has_content(minutes: dict[str, Any]) -> bool:
    return bool(minutes.get("minutes_md") or minutes.get("minutes_json"))


def _formal_derivation_quality_blocked(event_source: dict[str, Any]) -> bool:
    return (
        str(event_source.get("input_source") or "") in ASR_SEMANTIC_QUALITY_FORMAL_INPUT_SOURCES
        and (event_source.get("asr_semantic_quality") or {}).get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER
    )


def _asr_live_session_hidden_from_default_history(record: dict[str, Any]) -> bool:
    event_source = _asr_live_event_source_metadata(record)
    input_source = str(event_source.get("input_source") or "")
    ingest_mode = str(event_source.get("ingest_mode") or record.get("ingest_mode") or "")
    provider = str(record.get("provider") or "")
    acceptance_blockers = set(event_source.get("acceptance_blockers") or [])
    if bool(event_source.get("is_mock")):
        return True
    if event_source.get("provider_mode") == "mock":
        return True
    if ingest_mode in {"mock_asr_session", "local_asr_event_file"}:
        return True
    if input_source in {"mock", "local_event_file", "simulated_realtime_wav"}:
        return True
    if provider in {"local_mock_asr", "fake"}:
        return True
    return bool(
        {
            "mock_or_demo_session",
            "local_event_file_not_real_input",
        }
        & acceptance_blockers
    )


def _merge_records_by_id(
    existing: list[dict[str, Any]],
    incoming: list[dict[str, Any]],
    *,
    key: str,
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {str(item.get(key, index)): dict(item) for index, item in enumerate(existing)}
    for index, item in enumerate(incoming):
        merged[str(item.get(key, f"incoming_{index}"))] = dict(item)
    return list(merged.values())


def _audio_media_type(audio_format: str) -> str:
    if audio_format == "wav":
        return "audio/wav"
    if audio_format == "mp3":
        return "audio/mpeg"
    if audio_format in {"m4a", "mp4"}:
        return "audio/mp4"
    return "application/octet-stream"


def _persist_asr_live_record_fields(
    asr_live_repo: Any,
    record: dict[str, Any],
    **fields: Any,
) -> dict[str, Any]:
    session_id = str(record.get("session_id") or "")
    return asr_live_repo.update(
        session_id,
        lambda latest: {**latest, **fields},
    )


def _realtime_asr_providers(data_dir=None) -> list[str]:
    providers: list[str] = []
    if asr_stream.funasr_realtime_available():
        providers.append("funasr_realtime")
    from ..asr.engine_registry import SHERPA, engine_spec
    from ..runtime_paths import sherpa_python
    if sherpa_python(asr_stream._SHERPA_VENV_PY).is_file() and not engine_spec(SHERPA, data_dir).missing():
        providers.append(SHERPA)
    return providers


def _effective_asr_degradation_reasons(record: dict[str, Any]) -> list[str]:
    reasons = [str(reason) for reason in record.get("degradation_reasons") or [] if str(reason)]
    backfill = dict(record.get("transcript_backfill") or {})
    if backfill.get("status") == "completed":
        reasons = [reason for reason in reasons if reason != "stream_interrupted"]
    return list(dict.fromkeys(reasons))


def _asr_live_event_source_metadata(record: dict[str, Any]) -> dict[str, Any]:
    provider = str(record.get("provider") or "")
    is_mock_value = record.get("is_mock")
    is_mock = (
        bool(is_mock_value)
        if isinstance(is_mock_value, bool)
        else provider in {"local_mock_asr", "fake"} or str(record.get("ingest_mode") or "") == "mock_asr_session"
    )
    metadata = asr_event_source_metadata(provider, is_mock=is_mock)
    metadata["provider_mode"] = str(record.get("provider_mode") or ("mock" if is_mock else "real"))
    ingest_mode = str(record.get("ingest_mode") or "")
    if ingest_mode:
        metadata["ingest_mode"] = ingest_mode
    metadata["asr_fallback_used"] = bool(record.get("asr_fallback_used", False))
    degradation_reasons = [
        reason for reason in _effective_asr_degradation_reasons(record) if reason != ASR_SEMANTIC_QUALITY_BLOCKER
    ]
    stored_quality = _stored_semantic_quality(record)
    canonical_transcript = project_canonical_transcript(
        session_id=str(record.get("session_id") or ""),
        events=list(record.get("events") or []),
    )
    canonical_text = str(canonical_transcript.get("full_text") or "").strip()
    semantic_quality = evaluate_semantic_quality(canonical_text) if canonical_text else stored_quality
    metadata["asr_semantic_quality"] = semantic_quality
    if semantic_quality.get("blocker") == ASR_SEMANTIC_QUALITY_BLOCKER:
        degradation_reasons.append(ASR_SEMANTIC_QUALITY_BLOCKER)
    metadata["degradation_reasons"] = list(dict.fromkeys(degradation_reasons))
    if record.get("post_meeting_asr_profile"):
        metadata["post_meeting_asr_profile"] = dict(record.get("post_meeting_asr_profile") or {})
    if record.get("asr_runtime_profile"):
        metadata["asr_runtime_profile"] = dict(record.get("asr_runtime_profile") or {})
    input_source = _asr_live_input_source(record, provider=provider, is_mock=is_mock, ingest_mode=ingest_mode)
    metadata["input_source"] = input_source
    transcript_stats = _asr_live_transcript_stats(record)
    metadata.update(transcript_stats)
    acceptance_blockers = _asr_live_acceptance_blockers(
        provider_mode=str(metadata["provider_mode"]),
        is_mock=is_mock,
        input_source=input_source,
        ingest_mode=ingest_mode,
        asr_fallback_used=bool(metadata["asr_fallback_used"]),
        degradation_reasons=list(metadata["degradation_reasons"]),
        final_count=int(transcript_stats["final_count"]),
        non_empty_final_count=int(transcript_stats["non_empty_final_count"]),
        non_empty_transcript=bool(transcript_stats["non_empty_transcript"]),
    )
    metadata["acceptance_eligible"] = not acceptance_blockers
    metadata["acceptance_blockers"] = acceptance_blockers
    return metadata


def _stored_semantic_quality(record):
    return dict(
        record.get("asr_semantic_quality")
        or {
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


def _post_meeting_asr_profile(asr_report: dict[str, Any]) -> dict[str, Any]:
    raw = dict(asr_report.get("raw") or {})
    batch = dict(asr_report.get("batch") or {})
    profile = {
        "provider": raw.get("provider"),
        "mode": raw.get("mode"),
        "model_id": raw.get("model_id") or batch.get("model_id"),
        "model_resolution": raw.get("model_resolution") or batch.get("model_resolution"),
        "model_download_status": raw.get("model_download_status") or batch.get("model_download_status"),
        "vad_model_status": raw.get("vad_model_status") or batch.get("vad_model_status"),
        "punc_model_status": raw.get("punc_model_status") or batch.get("punc_model_status"),
        "batch_mode": batch.get("batch_mode"),
        "audio_duration_seconds": asr_report.get("audio_duration_seconds"),
        "rtf": asr_report.get("rtf"),
        "transcribe_only_rtf": batch.get("transcribe_only_rtf"),
        "safe_to_download_models": batch.get("safe_to_download_models"),
        "safe_to_call_remote_asr": batch.get("safe_to_call_remote_asr"),
        "safe_to_call_llm": batch.get("safe_to_call_llm"),
    }
    return {key: value for key, value in profile.items() if value is not None and value != "" and value != []}


def _asr_live_transcript_stats(record: dict[str, Any]) -> dict[str, Any]:
    partial_count = 0
    final_count = 0
    non_empty_final_count = 0
    fragments: list[str] = []
    for event in record.get("events") or []:
        if event.get("event_type") == "transcript_partial":
            partial_count += 1
            continue
        if event.get("event_type") != "transcript_final":
            continue
        final_count += 1
        payload = event.get("payload") or {}
        text = str(payload.get("normalized_text") or payload.get("text") or event.get("text") or "").strip()
        if text:
            non_empty_final_count += 1
            fragments.append(text)
    return {
        "partial_count": partial_count,
        "final_count": final_count,
        "non_empty_final_count": non_empty_final_count,
        "non_empty_transcript": bool(fragments),
        "transcript_chars": sum(len(fragment) for fragment in fragments),
    }


def _asr_live_input_source(
    record: dict[str, Any],
    *,
    provider: str,
    is_mock: bool,
    ingest_mode: str,
) -> str:
    explicit_source = str(record.get("audio_source") or record.get("input_source") or "")
    if explicit_source:
        return explicit_source
    if is_mock or ingest_mode == "mock_asr_session":
        return "mock"
    if ingest_mode == "local_asr_event_file":
        return "local_event_file"
    if provider == "local_funasr_batch":
        return "uploaded_file"
    if provider in {"sherpa_xasr_960", "sherpa_onnx_realtime", "funasr_realtime"}:
        return "real_mic"
    return "unknown"


def _asr_live_acceptance_blockers(
    *,
    provider_mode: str,
    is_mock: bool,
    input_source: str,
    ingest_mode: str,
    asr_fallback_used: bool,
    degradation_reasons: list[str],
    final_count: int,
    non_empty_final_count: int,
    non_empty_transcript: bool,
) -> list[str]:
    blockers: list[str] = []
    if is_mock or ingest_mode == "mock_asr_session":
        blockers.append("mock_or_demo_session")
    if ingest_mode == "local_asr_event_file" or input_source == "local_event_file":
        blockers.append("local_event_file_not_real_input")
    if provider_mode != "real":
        blockers.append("asr_provider_not_real")
    if asr_fallback_used:
        blockers.append("asr_fallback_used")
    safety_degradation_reasons = [
        reason for reason in degradation_reasons if reason not in _NON_BLOCKING_ASR_RESOURCE_POLICY_REASONS
    ]
    if "asr_semantic_quality_blocked" in safety_degradation_reasons:
        blockers.append("asr_semantic_quality_blocked")
    if safety_degradation_reasons:
        blockers.append("degraded_asr_session")
    if input_source not in {
        "real_mic",
        "browser_live_mic",
        "uploaded_file",
        "simulated_realtime_wav",
        "real_mic_recorded_wav",
    }:
        blockers.append("input_source_not_acceptance_lane")
    if final_count < 1:
        blockers.append("asr_final_missing")
    if non_empty_final_count < 1 or not non_empty_transcript:
        blockers.append("asr_transcript_empty")
    return blockers


def _enabled_llm_execution_blockers(record: dict[str, Any]) -> list[str]:
    metadata = _asr_live_event_source_metadata(record)
    blockers = list(metadata.get("acceptance_blockers") or [])
    return [blocker for blocker in blockers if blocker != "input_source_not_acceptance_lane"]


def _dedupe_strings(values: list[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result
