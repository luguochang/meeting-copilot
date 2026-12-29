import asyncio
from fastapi import HTTPException
from fastapi.testclient import TestClient
import hashlib
import httpx
from io import BytesIO
import json
import pytest
import re
import sqlite3
import struct
import threading
import time
import wave

from pi_coach_fixture import create_app_with_pi_enabled
from meeting_copilot_web_mvp.app import (
    ProviderRuntimeNotConfiguredDeferred,
    _commit_v2_transcript_revisions,
    _live_asr_record_is_finalized,
    create_app,
)
from meeting_copilot_web_mvp import app as app_module
from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp import realtime_transcript_correction
from meeting_copilot_web_mvp.audio_assets import RealtimeWavAssetWriter


@pytest.fixture(autouse=True)
def _configured_correction_budget_rates(monkeypatch):
    """Keep integration fixtures on the explicitly configured provider path."""

    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "1")
    monkeypatch.setenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", "1")


def _final_event(segment_id: str = "segment-1", text: str = "需要确认发布负责人。"):
    return {
        "event_type": "final",
        "segment_id": segment_id,
        "text": text,
        "normalized_text": text,
        "start_ms": 100,
        "end_ms": 900,
    }


def _revision_event(
    *,
    segment_id: str,
    original_text: str,
    corrected_text: str,
    revision_id: str | None = None,
    policy_version: str | None = realtime_transcript_correction.POLICY_VERSION,
):
    correction = (
        {"policy_version": policy_version}
        if policy_version is not None
        else {}
    )
    return {
        "id": revision_id or f"transcript_revision:{segment_id}:rtc-v1",
        "event_type": "transcript_revision",
        "payload": {
            "segment_id": f"{segment_id}:rtc-v1",
            "supersedes_segment_id": segment_id,
            "revision_of": segment_id,
            "original_text": original_text,
            "normalized_text": corrected_text,
            "correction": correction,
        },
    }


def test_realtime_correction_provider_failures_keep_a_safe_error_provenance():
    assert app_module._realtime_correction_provider_error_code(
        llm_service.LlmProviderTransportError("timeout")
    ) == "provider_timeout"
    assert app_module._realtime_correction_provider_error_code(
        llm_service.LlmProviderTransportError("transport")
    ) == "provider_transport"
    assert app_module._realtime_correction_provider_error_code(
        llm_service.LlmProviderHttpError(502)
    ) == "provider_502"


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        (
            "ASR live session meeting-1 is not eligible for realtime correction; blockers: degraded_asr_session",
            app_module.DEGRADED_ASR_SESSION,
        ),
        (
            "ASR live session meeting-1 is not eligible for realtime correction; blockers: asr_semantic_quality_blocked, degraded_asr_session",
            app_module.CORRECTION_BLOCKED_BY_ASR_QUALITY,
        ),
    ],
)
def test_realtime_correction_asr_blocker_409_maps_to_terminal_code(detail, expected):
    error = HTTPException(status_code=409, detail=detail)

    assert app_module._realtime_correction_blocker_error_code(error) == expected


def test_realtime_correction_non_blocker_409_is_not_classified_as_asr_quality():
    error = HTTPException(
        status_code=409,
        detail="Realtime correction reservation no longer matches persisted final segments",
    )

    assert app_module._realtime_correction_blocker_error_code(error) is None


def test_final_commit_creates_normalized_snapshot_and_two_durable_jobs(tmp_path):
    app = create_app(data_dir=tmp_path)

    first = app.state.commit_v2_final("meeting-1", _final_event())
    duplicate = app.state.commit_v2_final("meeting-1", _final_event())

    assert first["created"] is True
    assert duplicate["created"] is False
    snapshot = app.state.v2_persistence.get_snapshot("meeting-1")
    assert [segment["text"] for segment in snapshot["segments"]] == ["需要确认发布负责人。"]
    assert [job["kind"] for job in app.state.v2_persistence.list_jobs(meeting_id="meeting-1")] == [
        "correction",
        "suggestion",
    ]
    app.state.v2_persistence.close()


def test_realtime_coach_request_endpoint_is_idempotent_and_uses_user_request_trigger(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app_with_pi_enabled(data_dir=tmp_path, semantic_projection_mode="llm_first")
    app.state.commit_v2_final("coach-request", _final_event(text="发布前还需要确认负责人和回滚时间。"))

    client = TestClient(app)
    first = client.post(
        "/v2/meetings/coach-request/coach/request",
        headers={"Idempotency-Key": "request-1"},
        json={"request": "请检查发布前还缺哪些条件"},
    )
    replay = client.post(
        "/v2/meetings/coach-request/coach/request",
        headers={"Idempotency-Key": "request-1"},
        json={"request": "内容不同也应该复用原请求"},
    )

    assert first.status_code == 202
    assert replay.status_code == 202
    assert first.json()["trigger_type"] == "user_request"
    assert replay.json()["job"]["id"] == first.json()["job"]["id"]
    assert replay.json()["job"]["user_request"] == "请检查发布前还缺哪些条件"
    app.state.v2_persistence.close()


@pytest.mark.parametrize("legacy_settings", [False, True], ids=["new-workspace", "old-settings-without-pi"])
def test_pi_coach_switch_persists_and_blocks_manual_requests(tmp_path, monkeypatch, legacy_settings):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "test-only")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "pi")
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", "1")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    if legacy_settings:
        settings = app.state.settings_usage_repository.get_settings()
        del settings["suggestions"]["pi_coach_enabled"]
        app.state.settings_usage_repository.replace_settings(settings)
    client = TestClient(app)
    app.state.commit_v2_final("coach-switch", _final_event(text="发布前需要确认回滚时间。"))
    assert client.get("/settings/pi-coach").json() == {"enabled": True, "available": True}
    assert not client.patch("/settings/pi-coach", json={"enabled": False}).json()["enabled"]
    assert client.get("/v2/meetings/coach-switch/snapshot").json()["segments"][0]["text"] == "发布前需要确认回滚时间。"
    assert client.get("/settings").json()["asr"]["l2_correction_enabled"] is True
    assert client.patch("/settings", json={"suggestions": {"window_seconds": 40}}).status_code == 200
    assert client.get("/settings/pi-coach").json()["enabled"] is False
    app.state.v2_persistence.close()

    restored = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    restored_client = TestClient(restored)
    assert restored_client.get("/settings/pi-coach").json()["enabled"] is False
    snapshot = restored_client.get("/v2/meetings/coach-switch/snapshot").json()
    assert snapshot["runtime"]["ai"]["capabilities"]["proactive_suggestions"]["reason"] == "disabled_by_setting"
    coach_url = "/v2/meetings/coach-switch/coach/request"
    request = {"request": "请帮我核对回滚时间"}
    blocked = restored_client.post(coach_url, json=request)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["error"] == "pi_coach_disabled"
    assert not any(
        row.get("trigger_type") == "user_request"
        for row in restored.state.v2_persistence.list_jobs(meeting_id="coach-switch")
    )
    assert restored_client.patch("/settings/pi-coach", json={"enabled": True}).status_code == 200
    assert restored_client.post(coach_url, json=request).status_code == 202
    restored.state.v2_persistence.close()

    reopened = create_app(data_dir=tmp_path)
    reopened_client = TestClient(reopened)
    assert reopened_client.get("/settings/pi-coach").json() == {"enabled": True, "available": True}
    assert reopened_client.patch("/settings/pi-coach", json={"enabled": False}).json()["enabled"] is False
    assert reopened_client.get("/settings/llm-correction").json()["enabled"] is True
    reopened.state.v2_persistence.close()


def test_llm_correction_can_turn_off_without_changing_other_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://fixture.invalid/v1")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "fixture-only")
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "pi")
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", "1")
    app = create_app(data_dir=tmp_path)
    client = TestClient(app)
    assert client.patch("/settings/pi-coach", json={"enabled": True}).json()["enabled"] is True
    assert client.get("/settings/llm-correction").json() == {"enabled": True}
    assert client.patch("/settings/llm-correction", json={"enabled": False}).json() == {"enabled": False}
    assert client.get("/settings/pi-coach").json()["enabled"] is True
    capability = client.get("/providers/asr/correction-capability?correction_mode=llm_only").json()
    assert capability["llm_correction"]["enabled"] is False
    app.state.v2_persistence.close()


def test_realtime_coach_request_requires_current_transcript_and_live_meeting(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app_with_pi_enabled(data_dir=tmp_path, semantic_projection_mode="llm_first")
    client = TestClient(app)
    empty = client.post(
        "/v2/meetings/no-text/coach/request",
        headers={"Idempotency-Key": "request-empty"},
        json={"request": "请帮我判断"},
    )
    assert empty.status_code == 404

    created = client.post("/v2/meetings", json={"meeting_id": "empty-live"})
    assert created.status_code == 201
    no_transcript = client.post(
        "/v2/meetings/empty-live/coach/request",
        headers={"Idempotency-Key": "request-no-transcript"},
        json={"request": "请帮我判断"},
    )
    assert no_transcript.status_code == 409

    app.state.commit_v2_final("no-text", _final_event())
    app.state.v2_persistence.end_meeting(
        meeting_id="no-text", now_ms=2_000
    )
    ended = client.post(
        "/v2/meetings/no-text/coach/request",
        headers={"Idempotency-Key": "request-ended"},
        json={"request": "请帮我判断"},
    )
    assert ended.status_code == 409
    app.state.v2_persistence.close()


def test_provider_lane_clients_are_independent_and_have_bounded_pools(tmp_path, monkeypatch):
    monkeypatch.setenv("MEETING_COPILOT_PROVIDER_REALTIME_MAX_CONNECTIONS", "2")
    monkeypatch.setenv("MEETING_COPILOT_PROVIDER_CORRECTION_MAX_CONNECTIONS", "1")
    app = create_app(data_dir=tmp_path)

    with TestClient(app):
        general = app.state.streaming_llm_client
        realtime = app.state.realtime_llm_client
        correction = app.state.correction_llm_client

        assert general is not None
        assert realtime is not None
        assert correction is not None
        assert len({id(general), id(realtime), id(correction)}) == 3
        assert general._transport._pool._max_connections == 8
        assert realtime._transport._pool._max_connections == 2
        assert correction._transport._pool._max_connections == 1
        assert app.state.provider_lane_registry.realtime_max_active == 1
        assert app.state.provider_lane_registry.correction_max_active == 1


def test_pending_realtime_work_defers_correction_before_provider_call(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-defer"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [
                {
                    "event_type": "transcript_final",
                    "payload": {
                        "segment_id": "segment-1",
                        "text": "需要确认发布负责人。",
                        "normalized_text": "需要确认发布负责人。",
                    },
                }
            ],
        }
    )
    provider_calls: list[dict[str, object]] = []

    def correction_provider_call(raw, config, *, raise_on_failure=False):
        provider_calls.append(
            {
                "raw": raw,
                "model": config.model,
                "active_correction": app.state.provider_lane_registry.active_correction_count,
                "pending_realtime": app.state.provider_lane_registry.pending_realtime_count,
                "raise_on_failure": raise_on_failure,
            }
        )
        return raw, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, False

    monkeypatch.setattr(
        app_module.asr_correct,
        "correct_transcript",
        correction_provider_call,
    )
    correction_job = dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))

    with pytest.raises(app_module.CorrectionProviderPriorityDeferred) as deferred:
        app.state.v2_correction_job_handler_impl(correction_job)

    assert deferred.value.preserve_attempt is True
    assert deferred.value.retry_after_ms == app_module.REALTIME_CORRECTION_PRIORITY_RETRY_MS
    assert deferred.value.blocking_job_ids == (committed["job_ids"]["intelligence"],)
    assert provider_calls == []
    assert app.state.provider_lane_registry.active_correction_count == 0
    app.state.v2_persistence.close()


def test_pending_fast_answer_and_pi_both_defer_live_correction(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-fast-answer"
    event = _final_event(text="Redis Stream 和 Kafka 应该怎么选？")
    event["source_track"] = "system_audio"
    committed = app.state.commit_v2_final(meeting_id, event)
    correction_job = dict(
        app.state.v2_persistence.get_job(committed["job_ids"]["correction"])
    )

    with pytest.raises(app_module.CorrectionProviderPriorityDeferred) as deferred:
        app.state.v2_correction_job_handler_impl(correction_job)

    assert set(deferred.value.blocking_job_ids) == {
        committed["job_ids"]["answer"],
        committed["job_ids"]["intelligence"],
    }
    assert deferred.value.preserve_attempt is True
    app.state.v2_persistence.close()


def test_meeting_end_correction_bypasses_realtime_priority_gate(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    monkeypatch.delenv("LLM_GATEWAY_CORRECTION_MODEL", raising=False)
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-end-bypass"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [
                {
                    "event_type": "transcript_final",
                    "payload": {
                        "segment_id": "segment-1",
                        "text": "需要确认发布负责人。",
                        "normalized_text": "需要确认发布负责人。",
                    },
                }
            ],
        }
    )
    provider_calls: list[str] = []

    def correction_provider_call(raw, config, *, raise_on_failure=False):
        provider_calls.append(config.model)
        return raw, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, False

    monkeypatch.setattr(
        app_module.asr_correct,
        "correct_transcript",
        correction_provider_call,
    )
    app.state.v2_persistence.end_meeting(
        meeting_id=meeting_id,
        now_ms=int(time.time() * 1_000),
    )
    correction_job = dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))

    result = app.state.v2_correction_job_handler_impl(correction_job)

    assert result["called"] is True
    assert provider_calls == ["gpt-5.5"]
    app.state.v2_persistence.close()


def test_running_realtime_work_defers_correction_before_provider_call(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-running"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    intelligence_id = committed["job_ids"]["intelligence"]
    queued_intelligence = app.state.v2_persistence.get_job(intelligence_id)
    running_intelligence = app.state.v2_persistence.claim_next_job(
        worker_id="priority-running-intelligence",
        lane="intelligence",
        now_ms=int(queued_intelligence["next_attempt_at_ms"]),
        lease_ms=30_000,
    )
    assert running_intelligence is not None
    correction_job = dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))

    with pytest.raises(app_module.CorrectionProviderPriorityDeferred) as deferred:
        app.state.v2_correction_job_handler_impl(correction_job)

    assert deferred.value.blocking_job_ids == (intelligence_id,)
    assert deferred.value.preserve_attempt is True
    app.state.v2_persistence.close()


def test_aged_live_correction_is_not_starved_by_continuous_realtime_work(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    monkeypatch.delenv("LLM_GATEWAY_CORRECTION_MODEL", raising=False)
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-fairness"
    event = _final_event(text="Redis Stream 和 Kafka 应该怎么选？")
    event["source_track"] = "system_audio"
    committed = app.state.commit_v2_final(meeting_id, event)
    correction_job = dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))
    correction_job["created_at_ms"] = (
        int(time.time() * 1_000)
        - app_module.REALTIME_CORRECTION_MAX_PRIORITY_WAIT_MS
        - 1
    )
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [
                {
                    "event_type": "transcript_final",
                    "payload": {
                        "segment_id": "segment-1",
                        "text": "Redis Stream 和 Kafka 应该怎么选？",
                        "normalized_text": "Redis Stream 和 Kafka 应该怎么选？",
                    },
                }
            ],
        }
    )
    provider_calls: list[str] = []

    def correction_provider_call(raw, config, *, raise_on_failure=False):
        provider_calls.append(config.model)
        return raw, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, False

    monkeypatch.setattr(
        app_module.asr_correct,
        "correct_transcript",
        correction_provider_call,
    )

    result = app.state.v2_correction_job_handler_impl(correction_job)

    assert result["called"] is True
    assert provider_calls == ["gpt-5.5"]
    app.state.v2_persistence.close()


def test_expired_pending_realtime_work_does_not_defer_correction(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-expired"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    now_ms = int(time.time() * 1_000)
    with app.state.v2_persistence._write_transaction():
        app.state.v2_persistence._conn.execute(
            "UPDATE jobs SET deadline_at_ms = ?, status = 'pending' WHERE id = ?",
            (now_ms - 1, committed["job_ids"]["intelligence"]),
        )
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [],
        }
    )
    monkeypatch.setattr(
        app.state,
        "run_asr_live_session_realtime_corrections_once",
        lambda *_args, **_kwargs: {
            "session_id": meeting_id,
            "called": False,
            "gate": {"eligible": False, "reason": "no_unrevised_final"},
            "status": {},
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        },
    )

    result = app.state.v2_correction_job_handler_impl(
        dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))
    )

    assert result["called"] is False
    assert result["gate"]["reason"] == "no_unrevised_final"
    app.state.v2_persistence.close()


def test_realtime_correction_caps_async_provider_timeout_without_releasing_lane_early(
    tmp_path,
    monkeypatch,
):
    """The short cap bounds correction while its own lane lease is real."""

    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-timeout-cap"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [
                {
                    "event_type": "transcript_final",
                    "payload": {
                        "segment_id": "segment-1",
                        "text": "需要确认发布负责人。",
                        "normalized_text": "需要确认发布负责人。",
                    },
                }
            ],
        }
    )
    persistence = app.state.v2_persistence
    intelligence_job = persistence.claim_next_job(
        worker_id="timeout-cap-intelligence",
        lane="intelligence",
        now_ms=max(
            int(time.time() * 1_000),
            int(persistence.get_job(committed["job_ids"]["intelligence"])["next_attempt_at_ms"]),
        ),
        lease_ms=30_000,
    )
    assert intelligence_job is not None
    persistence.cancel_job(
        job_id=intelligence_job["id"],
        worker_id="timeout-cap-intelligence",
        now_ms=int(time.time() * 1_000),
        error_class="deadline_exceeded",
    )
    app.state.sync_realtime_provider_reservations()

    captured: dict[str, object] = {}

    def fake_correct(indexed_batch, config, *, raise_on_failure=False):
        captured.update(
            {
                "indexed_batch": indexed_batch,
                "timeout_seconds": config.timeout_seconds,
                "max_retries": config.max_retries,
                "raise_on_failure": raise_on_failure,
            }
        )
        return indexed_batch, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, False

    monkeypatch.setattr(app_module.asr_correct, "correct_transcript", fake_correct)
    correction_job = dict(persistence.get_job(committed["job_ids"]["correction"]))
    # Force the post-meeting correction path past the normal 15s batch debounce
    # so this test exercises the Provider timeout contract itself.
    correction_job["idempotency_key"] = "meeting.ended"
    result = app.state.v2_correction_job_handler_impl(correction_job)

    assert result["called"] is True
    assert captured["timeout_seconds"] == app_module.REALTIME_CORRECTION_PROVIDER_TIMEOUT_SECONDS
    assert captured["max_retries"] == 0
    assert captured["raise_on_failure"] is True
    # The lease is released only after the async provider call and all
    # projection bookkeeping have returned.
    assert app.state.provider_lane_registry.active_correction_count == 0
    persistence.close()


def test_correction_lane_releases_after_work_completes(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "provider-priority-recovery"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [],
        }
    )
    intelligence_job = app.state.v2_persistence.claim_next_job(
        worker_id="priority-recovery-intelligence",
        lane="intelligence",
        now_ms=max(
            int(time.time() * 1_000),
            int(
                app.state.v2_persistence.get_job(
                    committed["job_ids"]["intelligence"]
                )["next_attempt_at_ms"]
            ),
        ),
        lease_ms=30_000,
    )
    assert intelligence_job is not None
    app.state.v2_persistence.cancel_job(
        job_id=intelligence_job["id"],
        worker_id="priority-recovery-intelligence",
        now_ms=int(time.time() * 1_000),
        error_class="deadline_exceeded",
    )
    app.state.sync_realtime_provider_reservations()
    assert app.state.provider_lane_registry.pending_realtime_count == 0

    calls: list[tuple[str, bool]] = []

    def recovered_provider_path(session_id, request):
        calls.append((session_id, request.force))
        return {
            "session_id": session_id,
            "called": False,
            "gate": {"eligible": False, "reason": "no_unrevised_final"},
            "status": {},
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    app.state.run_asr_live_session_realtime_corrections_once = recovered_provider_path
    correction_job = app.state.v2_persistence.get_job(committed["job_ids"]["correction"])
    result = app.state.v2_correction_job_handler_impl(correction_job)

    assert calls == [(meeting_id, False)]
    assert result["called"] is False
    assert result["gate"]["reason"] == "no_unrevised_final"
    assert app.state.provider_lane_registry.active_correction_count == 0
    app.state.v2_persistence.close()


def test_end_meeting_releases_pending_pi_reservation_and_wakes_correction(
    tmp_path,
):
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    meeting_id = "end-meeting-pi-priority"
    committed = app.state.commit_v2_final(
        meeting_id,
        _final_event(
            text="我们需要确认发布负责人。上线前完成回滚演练。",
        ),
    )
    intelligence_id = committed["job_ids"]["intelligence"]
    assert app.state.provider_lane_registry.pending_realtime_count == 1

    class WakeRecorder:
        def __init__(self):
            self.lanes: list[str | None] = []

        def wake(self, lane: str | None = None):
            self.lanes.append(lane)

    recorder = WakeRecorder()
    app.state.v2_executor = recorder
    end_route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/v2/meetings/{meeting_id}/end"
    )
    response = end_route.endpoint(
        meeting_id,
        {"action": "end_and_review"},
    )

    cancelled = app.state.v2_persistence.get_job(intelligence_id)
    assert response["meeting"]["state"] == "ended"
    assert cancelled["status"] == "cancelled"
    assert cancelled["error_class"] == "meeting_ended"
    assert app.state.provider_lane_registry.pending_realtime_count == 0
    assert None in recorder.lanes
    assert "correction" in recorder.lanes
    assert app.state.v2_persistence.get_job(committed["job_ids"]["correction"])["status"] == "pending"
    app.state.v2_persistence.close()


def test_realtime_lane_sync_retains_running_intelligence_past_deadline(
    tmp_path,
):
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    committed = app.state.commit_v2_final(
        "running-past-deadline",
        _final_event(
            text="我们需要确认发布负责人。上线前完成回滚演练。",
        ),
    )
    persistence = app.state.v2_persistence
    intelligence_id = committed["job_ids"]["intelligence"]
    queued = persistence.get_job(intelligence_id)
    running = persistence.claim_next_job(
        worker_id="running-past-deadline-worker",
        lane="intelligence",
        now_ms=int(queued["next_attempt_at_ms"]),
        lease_ms=30_000,
    )
    assert running is not None

    # Force the durable deadline into the past while retaining a valid lease.
    with persistence._write_transaction():
        persistence._conn.execute(
            "UPDATE jobs SET deadline_at_ms = ? WHERE id = ?",
            (int(time.time() * 1_000) - 1, intelligence_id),
        )

    open_ids = app.state.sync_realtime_provider_reservations()

    assert intelligence_id in open_ids
    assert app.state.provider_lane_registry.pending_realtime_count == 1
    persistence.close()


def test_realtime_lane_capacity_wait_does_not_extend_intelligence_deadline(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", "0")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    occupied = app.state.provider_lane_registry.try_acquire_realtime("occupied-realtime-lane")
    assert occupied is not None
    committed = app.state.commit_v2_final(
        "provider-priority-deadline",
        _final_event(),
    )
    intelligence_id = committed["job_ids"]["intelligence"]
    job = app.state.v2_persistence.get_job(intelligence_id)
    original_deadline = int(job["deadline_at_ms"])
    job["deadline_at_ms"] = int(time.time() * 1_000) + 20
    test_deadline = int(job["deadline_at_ms"])

    # The persisted deadline is authoritative; mutate only this test copy so
    # the wrapper must use the durable value and never extend it.
    with pytest.raises(app_module.IntelligenceDeadlineExceeded):
        asyncio.run(app.state.v2_intelligence_job_handler_impl(job))

    occupied.release()
    app.state.provider_lane_registry.release_realtime_reservation("occupied-realtime-lane")
    assert job["deadline_at_ms"] == test_deadline
    assert app.state.v2_persistence.get_job(intelligence_id)["deadline_at_ms"] == original_deadline
    assert original_deadline > 0
    app.state.v2_persistence.close()


def test_ai_job_handlers_wait_without_consuming_work_before_provider_sync(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setattr(
        llm_service.LlmConfig,
        "from_env",
        classmethod(lambda _cls: None),
    )
    app = create_app(data_dir=tmp_path)
    committed = app.state.commit_v2_final("meeting-1", _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "events": [
                {
                    "id": "transcript_final:segment-1",
                    "event_type": "transcript_final",
                    "payload": {
                        "segment_id": "segment-1",
                        "text": "需要确认发布负责人。",
                        "normalized_text": "需要确认发布负责人。",
                    },
                }
            ],
        }
    )
    jobs = {
        job["kind"]: job
        for job in app.state.v2_persistence.list_jobs(meeting_id="meeting-1")
    }

    with pytest.raises(ProviderRuntimeNotConfiguredDeferred) as correction_error:
        app.state.v2_correction_job_handler_impl(jobs["correction"])
    with pytest.raises(ProviderRuntimeNotConfiguredDeferred) as suggestion_error:
        asyncio.run(app.state.v2_suggestion_job_handler_impl(jobs["suggestion"]))
    now_ms = time.time_ns() // 1_000_000
    claimed_correction = app.state.v2_persistence.claim_next_job(
        worker_id="provider-wait-test",
        lane="correction",
        now_ms=now_ms,
        lease_ms=1_000,
    )
    assert claimed_correction is not None
    app.state.v2_persistence.defer_job(
        job_id=claimed_correction["id"],
        worker_id="provider-wait-test",
        now_ms=now_ms + 1,
        next_attempt_at_ms=now_ms + 10_000,
        error_class="ProviderRuntimeNotConfiguredDeferred",
    )
    with pytest.raises(ProviderRuntimeNotConfiguredDeferred):
        app.state.v2_post_job_handler_impls["minutes"](
            {"id": "minutes-job", "meeting_id": "meeting-1"}
        )
    with pytest.raises(ProviderRuntimeNotConfiguredDeferred):
        app.state.v2_post_job_handler_impls["approach"](
            {"id": "approach-job", "meeting_id": "meeting-1"}
        )

    assert committed["created"] is True
    assert correction_error.value.preserve_attempt is True
    assert suggestion_error.value.retry_after_ms == 10_000
    app.state.v2_persistence.close()


def test_correction_revision_commits_against_its_target_segment_and_replays_idempotently(
    tmp_path,
):
    app = create_app(data_dir=tmp_path)
    first_text = "接口先恢度百分之五。"
    corrected_text = "接口先灰度百分之五。"
    app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-1", text=first_text),
    )
    second = app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-2", text="随后观察错误率。"),
    )
    revision = _revision_event(
        segment_id="segment-1",
        original_text=first_text,
        corrected_text=corrected_text,
    )

    committed = _commit_v2_transcript_revisions(
        app.state.v2_persistence,
        meeting_id="meeting-1",
        causation_job_id=second["job_ids"]["correction"],
        revisions=[revision],
        max_input_transcript_seq=second["transcript_seq"],
        now_ms=2_000,
    )
    replayed = _commit_v2_transcript_revisions(
        app.state.v2_persistence,
        meeting_id="meeting-1",
        causation_job_id=second["job_ids"]["correction"],
        revisions=[revision],
        max_input_transcript_seq=second["transcript_seq"],
        now_ms=2_100,
    )

    segments = app.state.v2_persistence.list_transcript_segments(
        "meeting-1",
        limit=10,
    )["segments"]
    assert committed == {
        "revision_count": 1,
        "event_count": 1,
        "segment_ids": ["segment-1"],
    }
    assert replayed == {
        "revision_count": 1,
        "event_count": 0,
        "segment_ids": ["segment-1"],
    }
    assert [(segment["segment_id"], segment["revision"]) for segment in segments] == [
        ("segment-1", 2),
        ("segment-2", 1),
    ]
    assert segments[0]["normalized_text"] == corrected_text
    assert [
        event["type"]
        for event in app.state.v2_persistence.list_events("meeting-1")
        if event["type"] == "transcript.segment.revised"
    ] == ["transcript.segment.revised"]
    app.state.v2_persistence.close()


def test_correction_reconciliation_only_accepts_current_policy_revisions(tmp_path):
    app = create_app(data_dir=tmp_path)
    original_text = "接口先恢度百分之五。"
    app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-1", text=original_text),
    )

    reconciliation = _commit_v2_transcript_revisions(
        app.state.v2_persistence,
        meeting_id="meeting-1",
        causation_job_id="correction-job",
        revisions=[
            _revision_event(
                segment_id="segment-1",
                original_text=original_text,
                corrected_text="旧策略修正文本。",
                revision_id="transcript_revision:segment-1:old-policy",
                policy_version="realtime-transcript-correction.v0",
            ),
            _revision_event(
                segment_id="segment-1",
                original_text=original_text,
                corrected_text="无策略修正文本。",
                revision_id="transcript_revision:segment-1:no-policy",
                policy_version=None,
            ),
        ],
        max_input_transcript_seq=1,
        now_ms=2_000,
    )

    segment = app.state.v2_persistence.get_transcript_segment(
        "meeting-1",
        "segment-1",
    )
    assert reconciliation == {
        "revision_count": 0,
        "event_count": 0,
        "segment_ids": [],
    }
    assert segment["normalized_text"] == original_text
    assert segment["revision"] == 1
    app.state.v2_persistence.close()


def test_correction_retry_recovers_current_policy_revision_already_in_legacy_repo(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    monkeypatch.setenv("LLM_GATEWAY_PROVIDER_LABEL", "team_gateway")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    app = create_app(data_dir=tmp_path)
    original_text = "接口先恢度百分之五。"
    corrected_text = "接口先灰度百分之五。"
    committed = app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-1", text=original_text),
    )
    revision = _revision_event(
        segment_id="segment-1",
        original_text=original_text,
        corrected_text=corrected_text,
    )
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [
                {
                    "id": "transcript_final:segment-1",
                    "event_type": "transcript_final",
                    "at_ms": 1_000,
                    "payload": {
                        "segment_id": "segment-1",
                        "text": original_text,
                        "normalized_text": original_text,
                        "start_ms": 100,
                        "end_ms": 900,
                    },
                },
                revision,
            ],
            "realtime_transcript_correction": {
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
                "status": "completed",
                "processed_segment_ids": ["segment-1"],
                "revised_segment_ids": ["segment-1"],
            },
        }
    )
    persistence = app.state.v2_persistence
    job = persistence.get_job(committed["job_ids"]["correction"])
    real_commit = persistence.commit_transcript_revision

    def fail_v2_projection_once(**_kwargs):
        raise RuntimeError("injected V2 projection failure")

    monkeypatch.setattr(
        persistence,
        "commit_transcript_revision",
        fail_v2_projection_once,
    )
    with pytest.raises(RuntimeError, match="injected V2 projection failure"):
        app.state.v2_correction_job_handler_impl(job)

    monkeypatch.setattr(persistence, "commit_transcript_revision", real_commit)
    recovered = app.state.v2_correction_job_handler_impl(job)

    segment = persistence.get_transcript_segment("meeting-1", "segment-1")
    assert recovered["called"] is False
    assert recovered["gate"]["reason"] == "no_unrevised_final"
    assert recovered["provider_revision_count"] == 0
    assert recovered["v2_reconciliation"] == {
        "revision_count": 1,
        "event_count": 1,
        "segment_ids": ["segment-1"],
        "superseded_job_count": 0,
    }
    assert segment["normalized_text"] == corrected_text
    assert segment["revision"] == 2
    app.state.v2_persistence.close()


def test_correction_job_output_is_bounded_and_omits_cumulative_transcript_state(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path)
    committed = app.state.commit_v2_final("meeting-1", _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "events": [],
        }
    )
    segment_ids = [f"segment-{index}" for index in range(200)]
    monkeypatch.setattr(
        app.state,
        "run_asr_live_session_realtime_corrections_once",
        lambda *_args, **_kwargs: {
            "session_id": "meeting-1",
            "called": False,
            "gate": {
                "eligible": False,
                "reason": "no_unrevised_final",
                "final_events": [
                    {"payload": {"segment_id": segment_id, "text": "不应进入任务结果" * 100}}
                    for segment_id in segment_ids
                ],
                "segment_ids": segment_ids,
                "total_chars": 12_000,
                "elapsed_ms": 1_000,
                "retry_after_ms": 0,
                "oversized_segment_ids": [],
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
            },
            "status": {
                "status": "completed",
                "policy_version": realtime_transcript_correction.POLICY_VERSION,
                "processed_segment_ids": segment_ids,
                "revised_segment_ids": segment_ids[:100],
                "batch_audits": [{"private_transcript": "不应进入任务结果" * 100}],
            },
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        },
    )
    job = app.state.v2_persistence.get_job(committed["job_ids"]["correction"])

    output = app.state.v2_correction_job_handler_impl(job)

    assert "final_events" not in output["gate"]
    assert "segment_ids" not in output["gate"]
    assert output["gate"]["segment_count"] == 200
    assert "processed_segment_ids" not in output["status"]
    assert "revised_segment_ids" not in output["status"]
    assert "batch_audits" not in output["status"]
    assert output["status"]["processed_segment_count"] == 200
    assert output["status"]["revised_segment_count"] == 100
    serialized = json.dumps(output, ensure_ascii=False)
    assert "不应进入任务结果" not in serialized
    assert len(serialized) < 2_048
    app.state.v2_persistence.close()


def test_batched_no_change_correction_settles_every_covered_segment(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    first = app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-1", text="接口新增 trace_id 字段。"),
    )
    second = app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-2", text="老版本调用方需要保持兼容。"),
    )
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "events": [],
        }
    )
    monkeypatch.setattr(
        app.state,
        "run_asr_live_session_realtime_corrections_once",
        lambda *_args, **_kwargs: {
            "session_id": "meeting-1",
            "called": True,
            "gate": {
                "eligible": True,
                "reason": "eligible",
                "segment_ids": ["segment-1", "segment-2"],
            },
            "status": {
                "status": "completed",
                "processed_segment_ids": ["segment-1", "segment-2"],
                "revised_segment_ids": [],
            },
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": ["segment-1", "segment-2"],
        },
    )

    # Batch reconciliation is a post-meeting operation here. Ending the
    # meeting cancels the pending Pi window and exercises the real bypass
    # rather than mutating the job's idempotency key in the test.
    app.state.v2_persistence.end_meeting(
        meeting_id="meeting-1",
        now_ms=int(time.time() * 1_000),
    )
    job = app.state.v2_persistence.get_job(second["job_ids"]["correction"])
    output = app.state.v2_correction_job_handler_impl(job)

    segments = app.state.v2_persistence.list_transcript_segments(
        "meeting-1",
        limit=10,
    )["segments"]
    assert output["no_revision_segment_count"] == 2
    assert [segment["correction_status"] for segment in segments] == [
        "no_change",
        "no_change",
    ]
    assert app.state.v2_persistence.get_job(first["job_ids"]["correction"])["status"] == "cancelled"
    app.state.v2_persistence.close()


def test_semantic_quality_blocked_suggestion_waits_for_same_segment_correction(
    tmp_path,
):
    async def scenario():
        app = create_app(data_dir=tmp_path)
        raw_text = (
            "接口先灰度百分之五，P99 延迟超过九百毫秒就回滚。"
            " aror olderker laack reqzzxqv noizzz qqqq redster toymant"
        )
        committed = app.state.commit_v2_final(
            "meeting-1",
            _final_event(text=raw_text),
        )
        app.state.asr_live_repository.create(
            {
                "session_id": "meeting-1",
                "source": "live_asr_stream",
                "trace_kind": "live_event",
                "provider": "funasr_realtime",
                "provider_mode": "real",
                "is_mock": False,
                "input_source": "microphone",
                "degradation_reasons": ["asr_semantic_quality_blocked"],
                "asr_semantic_quality": {
                    "status": "blocked",
                    "blocker": "asr_semantic_quality_blocked",
                },
                "events": [
                    {
                        "id": "transcript_final:segment-1",
                        "event_type": "transcript_final",
                        "payload": {
                            "segment_id": "segment-1",
                            "text": raw_text,
                            "normalized_text": raw_text,
                        },
                    }
                ],
            }
        )
        now_ms = int(time.time() * 1_000)
        claimed = app.state.v2_persistence.claim_next_job(
            worker_id="suggestion-worker",
            lane="suggestion",
            now_ms=now_ms,
            lease_ms=60_000,
        )
        assert claimed is not None
        assert claimed["id"] == committed["job_ids"]["suggestion"]

        task = asyncio.create_task(app.state.v2_suggestion_job_handler_impl(claimed))
        await asyncio.sleep(0.05)
        assert not task.done()

        revised = app.state.v2_persistence.commit_transcript_revision(
            meeting_id="meeting-1",
            segment_id="segment-1",
            expected_evidence_hash=claimed["evidence_hash"],
            corrected_text="接口先灰度百分之五，P99 延迟超过九百毫秒就回滚。",
            revision_id="revision-1",
            now_ms=now_ms + 100,
            evidence_remap_reason="validated_meaning_preserved_correction",
        )
        assert revised is not None
        output = await asyncio.wait_for(task, timeout=1)

        assert output == {
            "generated_card_count": 0,
            "reason": "evidence_superseded_before_generation",
        }
        assert app.state.v2_persistence.get_snapshot("meeting-1")["suggestions"] == []
        assert app.state.v2_persistence.get_job(claimed["id"])["status"] == "cancelled"
        app.state.v2_persistence.close()

    asyncio.run(scenario())


def test_correction_batch_deferral_uses_typed_retry_instead_of_invalid_trace_stage(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    app = create_app(data_dir=tmp_path)
    committed = app.state.commit_v2_final("meeting-1", _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "events": [],
        }
    )
    monkeypatch.setattr(
        app.state,
        "run_asr_live_session_realtime_corrections_once",
        lambda *_args, **_kwargs: {
            "called": False,
            "gate": {
                "eligible": False,
                "reason": "batch_gate_closed",
                "segment_ids": ["segment-1"],
                "elapsed_ms": 1_000,
            },
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        },
    )
    job = app.state.v2_persistence.get_job(committed["job_ids"]["correction"])

    with pytest.raises(app_module.CorrectionBatchDeferred) as deferred:
        app.state.v2_correction_job_handler_impl(job)

    assert deferred.value.retry_after_ms == (
        realtime_transcript_correction.MIN_INTERVAL_MS - 1_000
    )
    app.state.v2_persistence.close()


def test_v2_snapshot_and_event_endpoints_use_normalized_tables(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("meeting-1", _final_event())

    with TestClient(app) as client:
        snapshot = client.get("/v2/meetings/meeting-1/snapshot")
        events = client.get("/v2/meetings/meeting-1/events", params={"after_seq": 0})
        stream = client.get(
            "/v2/meetings/meeting-1/events",
            params={"after_seq": 0, "once": True},
            headers={"accept": "text/event-stream"},
        )

    assert snapshot.status_code == 200
    assert snapshot.json()["last_seq"] == events.json()["last_seq"]
    assert snapshot.json()["segments"][0]["segment_id"] == "segment-1"
    assert [job["kind"] for job in snapshot.json()["jobs"]] == [
        "correction",
        "suggestion",
    ]
    assert all("output" not in job and "evidence_hash" not in job for job in snapshot.json()["jobs"])
    assert snapshot.json()["current_topic"]["evidence_segment_ids"] == ["segment-1"]
    assert snapshot.json()["open_questions"][0]["status"] == "open"
    assert events.status_code == 200
    assert [event["type"] for event in events.json()["events"]][:3] == [
        "transcript.segment.finalized",
        "meeting.topic.updated",
        "meeting.open_question.updated",
    ]

    assert stream.status_code == 200
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert "id: 1\n" in stream.text
    assert "event: transcript.segment.finalized\n" in stream.text
    assert '"segment_id":"segment-1"' in stream.text


def test_v2_acceptance_evidence_endpoint_returns_one_hash_verified_database_view(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("meeting-1", _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "events": [{"event_type": "transcript_final", "text": "需要确认发布负责人。"}],
        }
    )
    app.state.settings_usage_repository.record_usage(
        session_id="meeting-1",
        purpose="coach",
        provider="deepseek",
        model="deepseek-v4-flash",
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
        timestamp_ms=1_100,
    )

    with TestClient(app) as client:
        response = client.get("/v2/meetings/meeting-1/acceptance-evidence")
        missing = client.get("/v2/meetings/missing/acceptance-evidence")
        invalid = client.get(
            "/v2/meetings/meeting-1/acceptance-evidence",
            params={"max_segments": 0},
        )

    assert response.status_code == 200
    capture = response.json()
    assert capture["schema_version"] == "meeting_copilot.acceptance_evidence.v1"
    assert capture["consistency"] == {"acceptance_eligible": True, "errors": []}
    assert capture["lineage"]["event_high_water_mark"] == capture["snapshot"]["last_seq"]
    assert capture["live_session"]["session_id"] == "meeting-1"
    assert capture["usage_ledger"][0]["total_tokens"] == 15
    unhashed = dict(capture)
    unhashed.pop("capture_sha256")
    unhashed.pop("captured_at_ms")
    assert capture["capture_sha256"] == hashlib.sha256(
        json.dumps(unhashed, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    assert missing.status_code == 404
    assert invalid.status_code == 422


def test_v2_entity_confirmation_endpoint_persists_candidate_status(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final(
        "meeting-1",
        _final_event(
            text="由李明负责在周五前完成数据库迁移。",
        ),
    )
    action = app.state.v2_persistence.get_snapshot("meeting-1")["action_items"][0]

    with TestClient(app) as client:
        response = client.post(
            f"/v2/meetings/meeting-1/entities/{action['id']}/confirm"
        )

    assert response.status_code == 200
    assert response.json()["entity"]["status"] == "confirmed"


def test_v2_json_export_carries_formal_meeting_facts(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final(
        "meeting-1",
        _final_event(
            text="结论是采用蓝绿发布方案。由李明负责在周五前完成数据库迁移。风险是双写数据不一致，需要先做校验。",
        ),
    )

    with TestClient(app) as client:
        response = client.get("/v2/meetings/meeting-1/export", params={"format": "json"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["decision_candidates"][0]["evidence"]["segment_id"] == "segment-1"
    assert payload["action_items"][0]["owner"] == "李明"
    assert payload["risks"][0]["mitigation"] == "先做校验"


def test_v2_event_endpoint_returns_a_bounded_page_contract(tmp_path):
    app = create_app(data_dir=tmp_path)
    for index in range(2):
        app.state.commit_v2_final(
            "meeting-1",
            _final_event(
                segment_id=f"page-segment-{index}",
                text=f"第{index + 1}段会议内容。",
            ),
        )

    with TestClient(app) as client:
        first = client.get("/v2/meetings/meeting-1/events", params={"limit": 2})
        invalid = client.get("/v2/meetings/meeting-1/events", params={"limit": 1_001})

    assert first.status_code == 200
    body = first.json()
    assert len(body["events"]) == 2
    assert body["has_more"] is True
    assert body["next_after_seq"] == body["events"][-1]["seq"]
    assert invalid.status_code == 422


def test_end_waits_for_live_asr_finalization_before_ending_and_scheduling_review(
    tmp_path,
):
    app = create_app(data_dir=tmp_path)
    persistence = app.state.v2_persistence
    persistence.create_meeting(meeting_id="meeting-1", title=None, now_ms=1_000)
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "events": [],
        }
    )

    def finish_asr_stream():
        time.sleep(0.05)
        app.state.commit_v2_final("meeting-1", _final_event())

        def add_end_of_stream(record):
            return {
                **record,
                "events": [
                    *list(record.get("events") or []),
                    {
                        "id": "end-of-stream",
                        "event_type": "end_of_stream",
                        "at_ms": 900,
                        "payload": {},
                    },
                ],
            }

        app.state.asr_live_repository.update("meeting-1", add_end_of_stream)

    finalizer = threading.Thread(target=finish_asr_stream)
    finalizer.start()
    started_at = time.monotonic()
    end_route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/v2/meetings/{meeting_id}/end"
    )
    response = end_route.endpoint(
        "meeting-1",
        {"action": "end_and_review"},
    )
    job_kinds = {
        job["kind"]
        for job in persistence.list_jobs(meeting_id="meeting-1")
    }
    finalizer.join(timeout=1)

    assert time.monotonic() - started_at >= 0.04
    snapshot = response["snapshot"]
    assert snapshot["runtime"]["phase"] == "ended"
    assert [segment["segment_id"] for segment in snapshot["segments"]] == [
        "segment-1"
    ]
    assert job_kinds >= {
        "correction",
        "suggestion",
        "minutes",
        "approach",
        "index",
    }


def test_notes_api_supports_selection_evidence_search_autosave_and_soft_delete(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.v2_persistence.create_meeting(
        meeting_id="notes-api-meeting",
        title="周会",
        now_ms=100,
    )

    with TestClient(app) as client:
        created_response = client.post(
            "/v2/meetings/notes-api-meeting/notes",
            json={
                "title": "",
                "body": "风险项需要在周五前关闭。",
                "source_kind": "selection",
                "evidence": [
                    {
                        "segment_id": "segment-risk",
                        "transcript_seq": 3,
                        "start_ms": 10_000,
                        "end_ms": 12_000,
                        "quote": "风险项需要在周五前关闭。",
                    }
                ],
            },
        )
        assert created_response.status_code == 201
        created = created_response.json()["note"]
        assert created["title"] == "风险项需要在周五前关闭"
        assert created["evidence"][0]["meeting_id"] == "notes-api-meeting"

        listed = client.get("/v2/notes", params={"query": "周五"})
        assert listed.status_code == 200
        assert [item["note_id"] for item in listed.json()["notes"]] == [created["note_id"]]

        edited_response = client.patch(
            f"/v2/notes/{created['note_id']}",
            json={
                "expected_version": created["version"],
                "title": "本周风险",
                "body": "风险项需要在周五前关闭，负责人待确认。",
            },
        )
        assert edited_response.status_code == 200
        edited = edited_response.json()["note"]
        assert edited["version"] == 2

        conflict = client.patch(
            f"/v2/notes/{created['note_id']}",
            json={"expected_version": 1, "body": "过期内容"},
        )
        assert conflict.status_code == 409

        deleted_response = client.delete(
            f"/v2/notes/{created['note_id']}",
            params={"expected_version": edited["version"]},
        )
        assert deleted_response.status_code == 200
        assert deleted_response.json()["note"]["status"] == "deleted"
        assert client.get("/v2/notes").json()["notes"] == []
        assert len(client.get("/v2/notes", params={"status": "deleted"}).json()["notes"]) == 1


def test_ask_ai_recent_scope_accepts_only_product_time_windows(tmp_path, monkeypatch):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("recent-window-meeting", _final_event())
    config = llm_service.LlmConfig(
        base_url="https://example.com/v1",
        api_key="test-key",
        model="test-model",
    )
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda _cls: config))

    with TestClient(app) as client:
        invalid = client.post(
            "/v2/meetings/recent-window-meeting/ask/stream",
            json={"question": "刚才说了什么？", "scope": "recent", "recent_minutes": 2},
        )

    assert invalid.status_code == 422
    assert invalid.json()["detail"] == "recent_minutes must be 1, 3, 5, or 10"


def test_same_ask_answer_can_create_independent_fact_and_action_item(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("entity-meeting", _final_event())
    evidence = [{
        "segment_id": "segment-1",
        "transcript_seq": 1,
        "start_ms": 100,
        "end_ms": 900,
        "quote": "需要确认发布负责人。",
    }]

    with TestClient(app) as client:
        fact = client.post(
            "/v2/meetings/entity-meeting/entities",
            json={
                "kind": "decision_candidate",
                "text": "先确认发布负责人，再安排上线。",
                "source_message_id": "assistant-1",
                "evidence": evidence,
            },
        )
        repeated_fact = client.post(
            "/v2/meetings/entity-meeting/entities",
            json={
                "kind": "decision_candidate",
                "text": "先确认发布负责人，再安排上线。",
                "source_message_id": "assistant-1",
                "evidence": evidence,
            },
        )
        action = client.post(
            "/v2/meetings/entity-meeting/entities",
            json={
                "kind": "action_item",
                "text": "先确认发布负责人，再安排上线。",
                "source_message_id": "assistant-1",
                "evidence": evidence,
            },
        )
        snapshot = client.get("/v2/meetings/entity-meeting/snapshot").json()

    assert fact.status_code == 201
    assert action.status_code == 201
    assert repeated_fact.json()["entity"]["id"] == fact.json()["entity"]["id"]
    assert len(snapshot["decision_candidates"]) == 1
    assert len(snapshot["action_items"]) == 1
    assert snapshot["action_items"][0]["owner"] is None
    assert snapshot["action_items"][0]["deadline"] is None


def test_end_waits_for_running_interrupted_tail_backfill(tmp_path):
    app = create_app(data_dir=tmp_path)
    persistence = app.state.v2_persistence
    persistence.create_meeting(meeting_id="meeting-backfill", title=None, now_ms=1_000)
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-backfill",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "degradation_reasons": ["stream_interrupted"],
            "transcript_backfill": {
                "schema_version": "transcript_backfill.v1",
                "status": "running",
                "capture_epoch": 1,
                "start_ms": 0,
                "end_ms": 900,
            },
            "events": [],
        }
    )

    def finish_backfill():
        time.sleep(0.05)

        def complete(record):
            return {
                **record,
                "transcript_backfill": {
                    **dict(record["transcript_backfill"]),
                    "status": "completed",
                    "segment_id": "microphone:e1:vad_endpoint_001",
                },
            }

        app.state.asr_live_repository.update("meeting-backfill", complete)

    finalizer = threading.Thread(target=finish_backfill)
    finalizer.start()
    end_route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/v2/meetings/{meeting_id}/end"
    )
    started_at = time.monotonic()
    response = end_route.endpoint(
        "meeting-backfill",
        {"action": "end_and_review"},
    )
    elapsed = time.monotonic() - started_at
    finalizer.join(timeout=1)

    assert elapsed >= 0.04
    assert response["snapshot"]["runtime"]["phase"] == "ended"
    assert app.state.asr_live_repository.get("meeting-backfill")["transcript_backfill"]["status"] == "completed"
    snapshot_route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/v2/meetings/{meeting_id}/snapshot"
    )
    recovered_snapshot = snapshot_route.endpoint("meeting-backfill")
    assert recovered_snapshot["diagnostics"]["degradation_reasons"] == []
    assert recovered_snapshot["diagnostics"]["transcript_backfill"]["status"] == "completed"
    recovered_record = app.state.asr_live_repository.get("meeting-backfill")
    assert recovered_record["degradation_reasons"] == ["stream_interrupted"]
    assert app_module._asr_live_event_source_metadata(recovered_record)["degradation_reasons"] == []


def test_snapshot_retains_interruption_warning_when_tail_backfill_fails(tmp_path):
    app = create_app(data_dir=tmp_path)
    persistence = app.state.v2_persistence
    persistence.create_meeting(meeting_id="meeting-backfill-failed", title=None, now_ms=1_000)
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-backfill-failed",
            "source": "live_asr_stream",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "degradation_reasons": ["stream_interrupted"],
            "transcript_backfill": {
                "schema_version": "transcript_backfill.v1",
                "status": "failed",
                "capture_epoch": 1,
                "start_ms": 0,
                "end_ms": 900,
                "error_class": "OfflineRefinementFailed",
            },
            "events": [],
        }
    )
    snapshot_route = next(
        route
        for route in app.routes
        if getattr(route, "path", None) == "/v2/meetings/{meeting_id}/snapshot"
    )

    snapshot = snapshot_route.endpoint("meeting-backfill-failed")

    assert snapshot["diagnostics"]["degradation_reasons"] == ["stream_interrupted"]
    assert snapshot["diagnostics"]["transcript_backfill"]["status"] == "failed"
    failed_record = app.state.asr_live_repository.get("meeting-backfill-failed")
    assert app_module._asr_live_event_source_metadata(failed_record)["degradation_reasons"] == [
        "stream_interrupted"
    ]


def test_end_accepts_normalized_evaluation_summary_as_live_asr_finalization():
    assert _live_asr_record_is_finalized(
        {
            "events": [
                {
                    "event_type": "evaluation_summary",
                    "payload": {"end_of_stream_event_count": 1},
                },
            ],
        }
    ) is True
    assert _live_asr_record_is_finalized(
        {
            "events": [
                {
                    "event_type": "evaluation_summary",
                    "payload": {"end_of_stream_event_count": 0},
                },
            ],
        }
    ) is False


def test_v2_snapshot_exposes_semantic_quality_pause_without_transcript_data(tmp_path):
    app = create_app(data_dir=tmp_path)
    persistence = app.state.v2_persistence
    persistence.create_meeting(meeting_id="meeting-quality", title=None, now_ms=1_000)
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-quality",
            "source": "live_asr_stream",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "degradation_reasons": ["asr_semantic_quality_blocked", "private_text_should_not_escape"],
            "formal_derivation_status": "suppressed_by_asr_semantic_quality",
            "events": [],
        }
    )

    response = TestClient(app).get("/v2/meetings/meeting-quality/snapshot")

    assert response.status_code == 200
    diagnostics = response.json()["diagnostics"]
    assert diagnostics["formal_derivation_status"] == "suppressed_by_asr_semantic_quality"
    assert diagnostics["degradation_reasons"] == ["asr_semantic_quality_blocked"]
    assert "private_text_should_not_escape" not in str(response.json())


def test_v2_snapshot_rechecks_stale_semantic_pause_when_transcript_is_usable(tmp_path):
    app = create_app(data_dir=tmp_path)
    persistence = app.state.v2_persistence
    persistence.create_meeting(meeting_id="meeting-quality-recovered", title=None, now_ms=1_000)
    text = (
        "官网代码用 TypeScript 和 React 构建，Cloudflare 配 DNS，Vercel 负责部署，"
        "DFC 今天提交 commit。"
    )
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-quality-recovered",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "degradation_reasons": ["asr_semantic_quality_blocked"],
            "asr_semantic_quality": {
                "status": "blocked",
                "blocker": "asr_semantic_quality_blocked",
            },
            "events": app_module.build_asr_live_events(
                session_id="meeting-quality-recovered",
                provider="funasr_realtime",
                streaming_events=[
                    {
                        "event_type": "final",
                        "segment_id": "segment-1",
                        "text": text,
                        "start_ms": 0,
                        "end_ms": 3_000,
                        "received_at_ms": 3_000,
                        "confidence": 0.9,
                    }
                ],
                is_mock=False,
            ),
        }
    )

    response = TestClient(app).get("/v2/meetings/meeting-quality-recovered/snapshot")

    assert response.status_code == 200
    diagnostics = response.json()["diagnostics"]
    assert diagnostics["formal_derivation_status"] == "available"
    assert "asr_semantic_quality_blocked" not in diagnostics["degradation_reasons"]


def test_app_lifecycle_runs_durable_jobs_without_browser_trigger(tmp_path):
    app = create_app(data_dir=tmp_path)
    seen: list[tuple[str, str]] = []

    def correction_handler(job):
        seen.append(("correction", job["id"]))
        return {"called": True, "transcript_revisions": []}

    def suggestion_handler(job):
        seen.append(("suggestion", job["id"]))
        return {"generated_card_count": 0, "runs": []}

    app.state.v2_correction_job_handler_impl = correction_handler
    app.state.v2_suggestion_job_handler_impl = suggestion_handler
    committed = app.state.commit_v2_final("meeting-1", _final_event())

    with TestClient(app):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            jobs = app.state.v2_persistence.list_jobs(meeting_id="meeting-1")
            # DB completion precedes the worker's terminal trace observer.
            # Wait for both under the same deadline; missing telemetry must
            # still fail, without treating the brief commit/observer gap as
            # a permanently missing lifecycle stage.
            if all(job["status"] == "succeeded" for job in jobs) and all(
                app.state.pipeline_traces.export(job_id)["execution"][
                    "required_stage_completeness"
                ]["complete"]
                for job_id in committed["job_ids"].values()
            ):
                break
            time.sleep(0.01)
        else:
            raise AssertionError(f"durable jobs did not complete: {jobs}")

        assert {lane for lane, _job_id in seen} == {"correction", "suggestion"}
        assert {job["status"] for job in jobs} == {"succeeded"}
        for job_id in committed["job_ids"].values():
            trace = app.state.pipeline_traces.export(job_id)
            assert "final_committed" in trace["stages"]
            assert "job_queued" in trace["stages"]
            assert "job_claimed" in trace["stages"]
            assert trace["execution"]["provenance"]["speech_endpoint"]["status"] == "observed"
            assert "source_track" in trace["execution"]["provenance"]["speech_endpoint"]["attributes"]
            assert trace["execution"]["required_stage_completeness"]["missing_stages"] == []


def test_correction_rates_missing_keeps_user_enabled_provider_path_available(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    monkeypatch.delenv("LLM_PROMPT_CNY_PER_1M_TOKENS", raising=False)
    monkeypatch.delenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", raising=False)
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-rates-missing"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [],
        }
    )
    persistence = app.state.v2_persistence
    provider_calls: list[object] = []

    async def provider_path(*_args, **_kwargs):
        provider_calls.append(object())
        return {
            "called": False,
            "gate": {"eligible": False, "reason": "no_unrevised_final"},
            "status": {},
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    app.state.run_asr_live_session_realtime_corrections_once_async = provider_path
    app.state.v2_suggestion_job_handler_impl = lambda _job: {"generated_card_count": 0}

    with TestClient(app):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            terminal = persistence.get_job(committed["job_ids"]["correction"])
            if terminal["status"] == "succeeded":
                break
            time.sleep(0.01)
        else:
            raise AssertionError(f"correction job did not become terminal: {terminal}")
        assert terminal["status"] == "succeeded"
        assert terminal["attempts"] == 1
        assert terminal["error_class"] is None
        assert terminal["max_attempts"] == 3
        assert committed["job_ids"]["correction"] == terminal["id"]
        assert len(provider_calls) == 1
        quality = app.state.wait_for_v2_correction_jobs("meeting-rates-missing", timeout_seconds=0.1)
        assert quality["correction_degraded"] is False
        assert quality["reason"] is None


def test_durable_correction_explicit_zero_rate_fails_before_provider(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "0")
    monkeypatch.setenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", "1")
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-rates-zero"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [],
        }
    )
    provider_calls: list[object] = []

    def provider_path(*_args, **_kwargs):
        provider_calls.append(object())
        return {
            "called": False,
            "gate": {"eligible": False, "reason": "no_unrevised_final"},
            "status": {},
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    app.state.run_asr_live_session_realtime_corrections_once = provider_path
    job = app.state.v2_persistence.get_job(committed["job_ids"]["correction"])

    with pytest.raises(app_module.CorrectionProviderTerminalDegraded) as blocked:
        app.state.v2_correction_job_handler_impl(job)

    assert str(blocked.value) == "correction_provider_rates_not_configured"
    assert provider_calls == []
    app.state.v2_persistence.close()


def test_durable_correction_asr_blocker_409_is_terminal_on_first_attempt(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-asr-blocker-terminal"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    provider_calls: list[object] = []

    def blocked_run_once(*_args, **_kwargs):
        provider_calls.append(object())
        raise HTTPException(
            status_code=409,
            detail=(
                f"ASR live session {meeting_id} is not eligible for realtime correction; "
                "blockers: degraded_asr_session"
            ),
        )

    app.state.run_asr_live_session_realtime_corrections_once = blocked_run_once
    job = dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))
    # A meeting-ended correction bypasses the live Pi priority deferral so the
    # test reaches the ASR eligibility branch deterministically.
    job["idempotency_key"] = "meeting.ended"

    with pytest.raises(app_module.CorrectionProviderTerminalDegraded) as blocked:
        app.state.v2_correction_job_handler_impl(job)

    assert blocked.value.durable_error_class == app_module.DEGRADED_ASR_SESSION
    assert len(provider_calls) == 1
    app.state.v2_persistence.close()


def test_durable_executor_persists_asr_blocker_without_retry_or_job_failed(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-asr-blocker-durable"
    committed = app.state.commit_v2_final(meeting_id, _final_event())

    def blocked_run_once(*_args, **_kwargs):
        raise HTTPException(
            status_code=409,
            detail=(
                f"ASR live session {meeting_id} is not eligible for realtime correction; "
                "blockers: asr_semantic_quality_blocked, degraded_asr_session"
            ),
        )

    app.state.run_asr_live_session_realtime_corrections_once = blocked_run_once
    app.state.run_asr_live_session_realtime_corrections_once_async = blocked_run_once
    persistence = app.state.v2_persistence
    persistence.end_meeting(meeting_id=meeting_id, now_ms=int(time.time() * 1_000))

    with TestClient(app):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            job = persistence.get_job(committed["job_ids"]["correction"])
            if job["status"] == "failed":
                break
            time.sleep(0.01)
        else:
            raise AssertionError(f"correction job did not become terminal: {job}")

        assert job["status"] == "failed"
        assert job["attempts"] == 1
        assert job["error_class"] == app_module.CORRECTION_BLOCKED_BY_ASR_QUALITY
        time.sleep(0.05)
        assert persistence.get_job(job["id"])["attempts"] == 1

    app.state.v2_persistence.close()


def test_disabled_correction_is_a_successful_noop_without_provider_or_rates(
    tmp_path,
    monkeypatch,
):
    """A disabled L2 lane must not be blocked by Provider billing/config gates."""

    for name in (
        "LLM_GATEWAY_BASE_URL",
        "LLM_GATEWAY_API_KEY",
        "LLM_GATEWAY_MODEL",
        "LLM_GATEWAY_IS_MOCK",
        "LLM_PROMPT_CNY_PER_1M_TOKENS",
        "LLM_COMPLETION_CNY_PER_1M_TOKENS",
    ):
        monkeypatch.delenv(name, raising=False)

    app = create_app(data_dir=tmp_path)
    settings = app.state.settings_usage_repository.get_settings()
    settings["asr"]["l2_correction_enabled"] = False
    app.state.settings_usage_repository.replace_settings(settings)
    committed = app.state.commit_v2_final("meeting-correction-disabled", _final_event())
    job = app.state.v2_persistence.get_job(committed["job_ids"]["correction"])

    result = app.state.v2_correction_job_handler_impl(job)

    assert result["called"] is False
    assert result["gate"]["reason"] == "disabled_by_setting"
    persistence = app.state.v2_persistence
    now_ms = time.time_ns() // 1_000_000 + 100
    claimed = persistence.claim_next_job(
        worker_id="disabled-correction", lane="correction", now_ms=now_ms, lease_ms=30_000,
    )
    assert claimed["id"] == job["id"]
    completed = persistence.complete_job(
        job_id=job["id"], worker_id="disabled-correction", now_ms=now_ms + 1, output=result,
    )
    assert completed["status"] == "succeeded"
    with TestClient(app) as client:
        saved = client.get("/v2/meetings/meeting-correction-disabled/transcript").json()["segments"][0]
    assert saved["correction_error_class"] == "correction_disabled_by_setting"
    assert saved["text"] == saved["normalized_text"]
    persistence.close()


def test_async_durable_correction_uses_abort_capable_provider_path_and_releases_lease(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "1")
    monkeypatch.setenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", "1")
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-async-correction"
    text = (
        "接口先灰度百分之五，如果错误率超过百分之零点一就回滚，"
        "负责人今天补齐监控看板和告警阈值，并确认发布窗口与回滚脚本。"
    )
    committed = app.state.commit_v2_final(meeting_id, _final_event(text=text))
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [
                {
                    "event_type": "transcript_final",
                    "payload": {
                        "segment_id": "segment-1",
                        "text": text,
                        "normalized_text": text,
                    },
                }
            ],
        }
    )
    seen: dict[str, object] = {}

    async def fake_async_correct(raw, config, *, client, abort, raise_on_failure):
        seen.update(
            {
                "raw": raw,
                "model": config.model,
                "client_type": type(client).__name__,
                "abort_type": type(abort).__name__,
                "raise_on_failure": raise_on_failure,
            }
        )
        return raw, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, False

    monkeypatch.setattr(app_module.asr_correct, "async_correct_transcript", fake_async_correct)
    job = dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))
    job["idempotency_key"] = "meeting.ended"

    result = asyncio.run(app.state.v2_correction_job_handler_async_impl(job))

    assert result["called"] is True
    assert result["no_revision_segment_count"] == 1
    assert seen["client_type"] == "AsyncHttpxLlmClient"
    assert seen["abort_type"] == "ProviderAbortHandle"
    assert seen["raise_on_failure"] is True
    assert app.state.provider_priority_arbiter.active_background_count == 0
    app.state.v2_persistence.close()


def test_cancelled_async_correction_waits_for_transport_unwind_before_releasing_provider_lease(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "1")
    monkeypatch.setenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", "1")
    async def run():
        app = create_app(data_dir=tmp_path)
        meeting_id = "meeting-async-correction-cancel"
        text = (
            "接口先灰度百分之五，如果错误率超过百分之零点一就回滚，"
            "负责人今天补齐监控看板和告警阈值，并确认发布窗口与回滚脚本。"
        )
        committed = app.state.commit_v2_final(meeting_id, _final_event(text=text))
        app.state.asr_live_repository.create(
            {
                "session_id": meeting_id,
                "source": "live_asr_stream",
                "trace_kind": "live_event",
                "provider": "funasr_realtime",
                "provider_mode": "real",
                "is_mock": False,
                "input_source": "browser_live_mic",
                "ingest_mode": "live_asr_stream",
                "asr_fallback_used": False,
                "degradation_reasons": [],
                "events": [
                    {
                        "event_type": "transcript_final",
                        "payload": {
                            "segment_id": "segment-1",
                            "text": text,
                            "normalized_text": text,
                        },
                    }
                ],
            }
        )

        class HangingAsyncTransport:
            def __init__(self):
                self.started = asyncio.Event()
                self.unwound = asyncio.Event()
                self.is_closed = False

            async def post(self, *_args, **_kwargs):
                self.started.set()
                try:
                    await asyncio.Future()
                finally:
                    self.unwound.set()

            async def aclose(self):
                self.is_closed = True

        transport = HangingAsyncTransport()
        app.state.streaming_llm_client = transport
        job = dict(app.state.v2_persistence.get_job(committed["job_ids"]["correction"]))
        job["idempotency_key"] = "meeting.ended"
        task = asyncio.create_task(app.state.v2_correction_job_handler_async_impl(job))
        async with asyncio.timeout(2.0):
            await transport.started.wait()
        # The hanging request owns the shared background lease until its
        # transport context unwinds. Cancellation must not release it early.
        assert app.state.provider_priority_arbiter.active_background_count == 1

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert transport.unwound.is_set()
        assert app.state.provider_priority_arbiter.active_background_count == 0
        app.state.v2_persistence.close()

    asyncio.run(run())


def test_correction_budget_rates_configured_reaches_provider_path(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "1")
    monkeypatch.setenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", "1")
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-rates-configured"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [],
        }
    )
    calls: list[tuple[str, bool]] = []

    def provider_path(session_id, request):
        calls.append((session_id, request.force))
        return {
            "session_id": session_id,
            "called": False,
            "gate": {"eligible": False, "reason": "no_unrevised_final"},
            "status": {},
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    app.state.run_asr_live_session_realtime_corrections_once = provider_path
    job = app.state.v2_persistence.get_job(committed["job_ids"]["correction"])

    result = app.state.v2_correction_job_handler_impl(job)

    assert calls == [(meeting_id, False)]
    assert result["called"] is False
    assert result["gate"]["reason"] == "no_unrevised_final"
    app.state.v2_persistence.close()


def test_correction_explicit_unmetered_reaches_durable_provider_path_without_rates(
    tmp_path,
    monkeypatch,
):
    """An explicit free test/local policy must not trip the paid-rate guard."""

    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    monkeypatch.setenv("LLM_CORRECTION_PRICING_MODE", "unmetered")
    monkeypatch.delenv("LLM_PROMPT_CNY_PER_1M_TOKENS", raising=False)
    monkeypatch.delenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", raising=False)
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-unmetered-correction"
    committed = app.state.commit_v2_final(meeting_id, _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": meeting_id,
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [],
        }
    )
    calls: list[tuple[str, bool]] = []

    def provider_path(session_id, request):
        calls.append((session_id, request.force))
        return {
            "session_id": session_id,
            "called": False,
            "gate": {"eligible": False, "reason": "no_unrevised_final"},
            "status": {},
            "revision_count": 0,
            "transcript_revisions": [],
            "no_revision_segment_ids": [],
        }

    app.state.run_asr_live_session_realtime_corrections_once = provider_path
    job = app.state.v2_persistence.get_job(committed["job_ids"]["correction"])

    result = app.state.v2_correction_job_handler_impl(job)

    assert calls == [(meeting_id, False)]
    assert result["called"] is False
    assert result["gate"]["reason"] == "no_unrevised_final"
    app.state.v2_persistence.close()


def test_post_meeting_jobs_degrade_without_blocking_when_correction_is_terminally_failed(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("meeting-1", _final_event())
    persistence = app.state.v2_persistence
    now_ms = time.time_ns() // 1_000_000
    correction = persistence.claim_next_job(
        worker_id="test-correction",
        lane="correction",
        now_ms=now_ms,
        lease_ms=30_000,
    )
    assert correction is not None
    persistence.fail_job(
        job_id=correction["id"],
        worker_id="test-correction",
        now_ms=now_ms + 1,
        error_class="CorrectionProjectionFailed",
    )

    quality = app.state.wait_for_v2_correction_jobs("meeting-1", timeout_seconds=0.1)

    assert quality["correction_degraded"] is True
    assert quality["reason"] == "correction_has_no_successful_job"

    persistence.close()


def test_post_meeting_jobs_accept_completed_realtime_correction_projection(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("meeting-1", _final_event())
    persistence = app.state.v2_persistence
    now_ms = time.time_ns() // 1_000_000
    correction = persistence.claim_next_job(
        worker_id="test-correction",
        lane="correction",
        now_ms=now_ms,
        lease_ms=30_000,
    )
    assert correction is not None
    persistence.fail_job(
        job_id=correction["id"],
        worker_id="test-correction",
        now_ms=now_ms + 1,
        error_class="CorrectionProjectionFailed",
    )
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "degradation_reasons": [],
            "events": [],
            "realtime_transcript_correction": {
                "status": "completed",
                "processed_segment_ids": [correction["evidence_segment_id"]],
                "terminal_failed_segment_ids": [],
            },
        }
    )

    quality = app.state.wait_for_v2_correction_jobs("meeting-1", timeout_seconds=0.1)

    assert quality["correction_degraded"] is False
    assert quality["reason"] is None
    assert quality["quality_source"] == "realtime_correction_projection"
    persistence.close()


def test_correction_failure_does_not_block_review_outputs_and_marks_degraded(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    monkeypatch.setattr(
        llm_service,
        "build_minutes_artifact",
        lambda *_args, **_kwargs: (
            "# 会议复盘\n\n已从原始文字生成。",
            {"background": "保留原始文字", "decisions": [], "action_items": [], "risks": [], "open_questions": [], "evidence_quotes": []},
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            False,
        ),
    )
    monkeypatch.setattr(
        llm_service,
        "build_approach_cards",
        lambda *_args, **_kwargs: (
            [],
            {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            False,
        ),
    )
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("meeting-1", _final_event())
    app.state.asr_live_repository.create(
        {
            "session_id": "meeting-1",
            "source": "live_asr_stream",
            "trace_kind": "live_event",
            "provider": "funasr_realtime",
            "provider_mode": "real",
            "is_mock": False,
            "input_source": "browser_live_mic",
            "ingest_mode": "live_asr_stream",
            "asr_fallback_used": False,
            "degradation_reasons": [],
            "events": [
                {
                    "id": "transcript_final:segment-1",
                    "event_type": "transcript_final",
                    "payload": {
                        "segment_id": "segment-1",
                        "text": "需要确认发布负责人。",
                        "normalized_text": "需要确认发布负责人。",
                    },
                }
            ],
        }
    )
    persistence = app.state.v2_persistence
    now_ms = time.time_ns() // 1_000_000
    persistence.end_meeting(meeting_id="meeting-1", now_ms=now_ms)
    while True:
        correction = persistence.claim_next_job(
            worker_id="failed-review-correction",
            lane="correction",
            now_ms=now_ms + 1,
            lease_ms=30_000,
        )
        if correction is None:
            break
        persistence.fail_job(
            job_id=correction["id"],
            worker_id="failed-review-correction",
            now_ms=now_ms + 2,
            error_class="TimeoutError",
        )

    review_jobs = {
        kind: persistence.claim_next_job(
            worker_id="review-output-test", lane=kind, now_ms=now_ms + 3, lease_ms=30_000,
        )
        for kind in ("minutes", "approach", "index")
    }

    outputs = {
        kind: app.state.v2_post_job_handler_impls[kind](review_jobs[kind])
        for kind in ("minutes", "approach", "index")
    }

    assert set(outputs) == {"minutes", "approach", "index"}
    assert all(output["correction_degraded"] is True for output in outputs.values())
    assert {
        output["correction_degraded_reason"]
        for output in outputs.values()
    } == {"correction_has_no_successful_job"}
    assert persistence.get_transcript_segment("meeting-1", "segment-1")["normalized_text"] == (
        "需要确认发布负责人。"
    )
    persistence.close()


def test_post_meeting_jobs_degrade_without_blocking_when_correction_is_cancelled(tmp_path):
    app = create_app(data_dir=tmp_path)
    committed = app.state.commit_v2_final("meeting-1", _final_event())
    persistence = app.state.v2_persistence
    cancelled = persistence.supersede_correction_jobs(
        meeting_id="meeting-1",
        segment_ids=[committed["segment_id"]],
        except_job_id="replacement-correction",
        now_ms=time.time_ns() // 1_000_000,
    )
    assert cancelled == 1

    quality = app.state.wait_for_v2_correction_jobs("meeting-1", timeout_seconds=0.1)

    assert quality["correction_degraded"] is True
    assert quality["reason"] == "correction_has_no_successful_job"

    persistence.close()


def test_post_meeting_wait_accepts_superseded_correction_with_successful_replacement(
    tmp_path,
):
    app = create_app(data_dir=tmp_path)
    first = app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-1"),
    )
    second = app.state.commit_v2_final(
        "meeting-1",
        _final_event(segment_id="segment-2", text="继续确认回滚窗口。"),
    )
    persistence = app.state.v2_persistence
    now_ms = time.time_ns() // 1_000_000
    assert persistence.supersede_correction_jobs(
        meeting_id="meeting-1",
        segment_ids=[first["segment_id"]],
        except_job_id=second["job_ids"]["correction"],
        now_ms=now_ms,
    ) == 1
    replacement = persistence.claim_next_job(
        worker_id="replacement-correction",
        lane="correction",
        now_ms=now_ms + 1,
        lease_ms=30_000,
    )
    assert replacement is not None
    assert replacement["id"] == second["job_ids"]["correction"]
    persistence.complete_job(
        job_id=replacement["id"],
        worker_id="replacement-correction",
        now_ms=now_ms + 2,
        output={"no_revision_needed": True},
    )

    app.state.wait_for_v2_correction_jobs("meeting-1", timeout_seconds=0.1)

    persistence.close()


def test_v2_minutes_job_persists_structured_minutes_for_review_actions(
    tmp_path,
    monkeypatch,
):
    class FakeClient:
        def post_json(self, url, headers, body, timeout):
            return {
                "choices": [{"message": {"content": json.dumps({
                    "background": "发布评审",
                    "decisions": ["先灰度 5%"],
                    "action_items": [{
                        "item": "确认回滚负责人",
                        "owner": "张三",
                        "deadline": "上线前",
                    }],
                    "risks": ["P99 延迟超标"],
                    "open_questions": ["监控 owner 是谁"],
                    "evidence_quotes": ["先灰度 5%"],
                }, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            }

    monkeypatch.setattr(llm_service, "HttpxLlmClient", lambda: FakeClient())
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-test")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    app = create_app(data_dir=tmp_path)
    meeting_id = "meeting-structured-minutes"
    transcript = "我们确认先灰度百分之五，P99 延迟超标就回滚，上线前由张三确认负责人和监控方案。"
    committed = app.state.commit_v2_final(
        meeting_id,
        _final_event(segment_id="segment-1", text=transcript),
    )
    app.state.asr_live_repository.create({
        "session_id": meeting_id,
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "provider": "funasr_realtime",
        "provider_mode": "real",
        "is_mock": False,
        "input_source": "browser_live_mic",
        "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False,
        "degradation_reasons": [],
        "events": [{
            "id": "transcript_final:segment-1",
            "event_type": "transcript_final",
            "at_ms": 1_000,
            "payload": {
                "segment_id": "segment-1",
                "text": transcript,
                "normalized_text": transcript,
                "start_ms": 100,
                "end_ms": 900,
            },
        }],
    })
    persistence = app.state.v2_persistence
    now_ms = time.time_ns() // 1_000_000
    persistence.end_meeting(meeting_id=meeting_id, now_ms=now_ms)
    while True:
        correction = persistence.claim_next_job(
            worker_id="structured-minutes-correction",
            lane="correction",
            now_ms=now_ms + 1,
            lease_ms=30_000,
        )
        if correction is None:
            break
        persistence.complete_job(
            job_id=correction["id"],
            worker_id="structured-minutes-correction",
            now_ms=now_ms + 2,
            output={"no_revision_needed": True},
        )
    minutes_job = persistence.claim_next_job(
        worker_id="structured-minutes-review", lane="minutes", now_ms=now_ms + 3, lease_ms=30_000,
    )

    result = app.state.v2_post_job_handler_impls["minutes"]({
        **minutes_job,
        "evidence_segment_id": committed["segment_id"],
    })
    snapshot = persistence.get_snapshot(meeting_id)

    assert result["v2_minutes"]["structured"]["decisions"] == ["先灰度 5%"]
    assert snapshot["minutes"]["structured"]["action_items"][0]["owner"] == "张三"
    assert "确认回滚负责人" in snapshot["minutes"]["markdown"]
    persistence.close()


def test_post_meeting_jobs_degrade_when_transcript_has_no_correction_job(
    tmp_path,
):
    app = create_app(data_dir=tmp_path)
    app.state.commit_v2_final("meeting-1", _final_event())
    with sqlite3.connect(tmp_path / "meeting_copilot.db") as connection:
        connection.execute(
            "DELETE FROM jobs WHERE meeting_id = ? AND kind = 'correction'",
            ("meeting-1",),
        )

    quality = app.state.wait_for_v2_correction_jobs("meeting-1", timeout_seconds=0.1)

    assert quality["correction_degraded"] is True
    assert quality["reason"] == "correction_jobs_missing"

    app.state.v2_persistence.close()


def test_later_correction_can_supersede_an_obsolete_failed_job(tmp_path):
    app = create_app(data_dir=tmp_path)
    committed = app.state.commit_v2_final("meeting-1", _final_event())
    persistence = app.state.v2_persistence
    now_ms = time.time_ns() // 1_000_000
    failed = persistence.claim_next_job(
        worker_id="failed-correction",
        lane="correction",
        now_ms=now_ms,
        lease_ms=30_000,
    )
    assert failed is not None
    persistence.fail_job(
        job_id=failed["id"],
        worker_id="failed-correction",
        now_ms=now_ms + 1,
        error_class="ReservationChanged",
    )

    superseded = persistence.supersede_correction_jobs(
        meeting_id="meeting-1",
        segment_ids=[committed["segment_id"]],
        except_job_id="replacement-correction",
        now_ms=now_ms + 2,
    )

    assert superseded == 1
    assert persistence.get_job(failed["id"])["status"] == "cancelled"
    assert persistence.get_job(failed["id"])["error_class"] == "evidence_superseded"
    persistence.close()


def test_v2_end_and_feedback_commands_persist_across_snapshot(tmp_path):
    app = create_app(data_dir=tmp_path)
    committed = app.state.commit_v2_final("meeting-1", _final_event())
    persistence = app.state.v2_persistence
    persistence.upsert_suggestion_draft(
        suggestion_id="suggestion-1",
        meeting_id="meeting-1",
        job_id=committed["job_ids"]["suggestion"],
        generation_id="generation-1",
        evidence_segment_id="segment-1",
        evidence_transcript_seq=1,
        evidence_hash=persistence.get_snapshot("meeting-1")["segments"][0]["evidence_hash"],
        state_revision=1,
        draft_text="建议确认发布负责人。",
        draft_seq=1,
        now_ms=2_000,
    )
    persistence.commit_suggestion(
        suggestion_id="suggestion-1",
        generation_id="generation-1",
        expected_evidence_hash=persistence.get_snapshot("meeting-1")["segments"][0]["evidence_hash"],
        final_draft_seq=1,
        text="建议确认发布负责人。",
        now_ms=2_100,
    )
    app.state.v2_correction_job_handler_impl = lambda job: {"job_id": job["id"]}
    app.state.v2_suggestion_job_handler_impl = lambda job: {"job_id": job["id"]}
    app.state.v2_post_job_handler_impls = {
        "minutes": lambda job: persistence.save_minutes(
            meeting_id=job["meeting_id"],
            job_id=job["id"],
            markdown="# 会议复盘\n\n已生成。",
            structured=None,
            degraded=False,
            now_ms=3_000,
        ),
        "approach": lambda job: persistence.save_approach_cards(
            meeting_id=job["meeting_id"],
            job_id=job["id"],
            cards=[{"suggestion_text": "保留回滚方案"}],
            degraded=False,
            now_ms=3_000,
        ),
        "index": lambda job: persistence.rebuild_search_document(
            meeting_id=job["meeting_id"],
            job_id=job["id"],
            now_ms=3_000,
        ),
    }

    with TestClient(app) as client:
        feedback = client.put(
            "/v2/meetings/meeting-1/suggestions/suggestion-1/feedback",
            json={"feedback": "kept"},
        )
        ended = client.post(
            "/v2/meetings/meeting-1/end",
            json={"action": "end_and_review"},
        )
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            jobs = persistence.list_jobs(meeting_id="meeting-1")
            if all(job["status"] == "succeeded" for job in jobs):
                break
            time.sleep(0.01)
        snapshot = client.get("/v2/meetings/meeting-1/snapshot").json()

    assert feedback.status_code == 200
    assert feedback.json()["suggestion"]["feedback"] == "kept"
    assert ended.status_code == 200
    assert snapshot["runtime"]["phase"] == "ended"
    assert snapshot["suggestions"][0]["feedback"] == "kept"
    assert snapshot["minutes"]["markdown"].startswith("# 会议复盘")
    assert snapshot["approach_cards"][0]["suggestion_text"] == "保留回滚方案"
    assert snapshot["review"]["status"] == "ready"
    assert snapshot["review"]["indexed"] is True
    assert {kind: job["status"] for kind, job in snapshot["review_jobs"].items()} == {
        "minutes": "succeeded",
        "approach": "succeeded",
        "index": "succeeded",
    }
    assert {job["status"] for job in jobs} == {"succeeded"}


def test_backend_serves_built_v2_workbench_and_hashed_assets(tmp_path):
    app = create_app(data_dir=tmp_path)

    with TestClient(app) as client:
        page = client.get("/workbench")
        script_path = re.search(r'<script[^>]+src="([^"]+\.js)"', page.text)
        assert script_path is not None
        script = client.get(script_path.group(1))

    assert page.status_code == 200
    assert '<div id="root"' in page.text
    assert "/workbench-assets/" in page.text
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]


def test_v2_delete_removes_normalized_facts_audio_and_keeps_audit(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.v2_correction_job_handler_impl = lambda job: {"job_id": job["id"]}
    app.state.v2_suggestion_job_handler_impl = lambda job: {"job_id": job["id"]}
    app.state.commit_v2_final("meeting-1", _final_event())
    audio_dir = tmp_path / "audio_assets" / "meeting-1"
    audio_dir.mkdir(parents=True)
    (audio_dir / "audio.wav").write_bytes(b"RIFF-test")

    with TestClient(app) as client:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            jobs = app.state.v2_persistence.list_jobs(meeting_id="meeting-1")
            if all(job["status"] == "succeeded" for job in jobs):
                break
            time.sleep(0.01)
        deleted = client.delete("/v2/meetings/meeting-1")
        repeated = client.delete("/v2/meetings/meeting-1")
        meeting_exists = app.state.v2_persistence.meeting_exists("meeting-1")
        remaining_jobs = app.state.v2_persistence.list_jobs(meeting_id="meeting-1")
        deletion_jobs = app.state.v2_persistence.list_deletion_jobs()

    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    deletion_job = deleted.json()["deletion_job"]
    assert deletion_job["status"] == "completed"
    assert deletion_job["attempts"] == 1
    assert repeated.status_code == 404
    assert not audio_dir.exists()
    assert meeting_exists is False
    assert remaining_jobs == []
    assert deletion_jobs == [deletion_job]


def test_v2_delete_cancels_active_capture_before_purging_files(tmp_path):
    app = create_app(data_dir=tmp_path)
    app.state.v2_persistence.create_meeting(
        meeting_id="active-delete",
        title=None,
        now_ms=1_000,
    )
    audio_dir = tmp_path / "audio_assets" / "active-delete"
    audio_dir.mkdir(parents=True)
    (audio_dir / "chunk.inprogress").write_bytes(b"active")
    capture_cancelled = asyncio.Event()

    async def run() -> None:
        async def active_capture() -> None:
            try:
                await asyncio.Future()
            finally:
                capture_cancelled.set()

        capture_task = asyncio.create_task(active_capture())
        app.state.active_v2_capture_tasks.setdefault("active-delete", set()).add(capture_task)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.delete("/v2/meetings/active-delete")

        assert response.status_code == 200
        assert capture_cancelled.is_set()
        assert capture_task.cancelled()

    asyncio.run(run())

    assert app.state.v2_persistence.is_meeting_tombstoned("active-delete") is True
    assert app.state.v2_persistence.meeting_exists("active-delete") is False
    assert not audio_dir.exists()
    app.state.v2_persistence.close()


@pytest.mark.parametrize(
    ("route", "expected_status"),
    (
        ("/live/asr/sessions/legacy-active-delete", 200),
        ("/sessions/legacy-active-delete", 204),
    ),
)
def test_legacy_delete_routes_share_capture_fence_and_prevent_recreation(
    tmp_path,
    route,
    expected_status,
):
    app = create_app(data_dir=tmp_path)
    record = {
        "session_id": "legacy-active-delete",
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "events": [],
        "audio": {},
    }
    app.state.asr_live_repository.create(record)
    audio_dir = tmp_path / "audio_assets" / "legacy-active-delete"
    audio_dir.mkdir(parents=True)
    (audio_dir / "chunk.inprogress").write_bytes(b"active")
    capture_cancelled = asyncio.Event()

    async def run() -> None:
        async def active_capture() -> None:
            try:
                await asyncio.Future()
            finally:
                capture_cancelled.set()

        capture_task = asyncio.create_task(active_capture())
        app.state.active_v2_capture_tasks.setdefault(
            "legacy-active-delete",
            set(),
        ).add(capture_task)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://testserver",
        ) as client:
            response = await client.delete(route)

        assert response.status_code == expected_status
        assert capture_cancelled.is_set()
        assert capture_task.cancelled()

    asyncio.run(run())

    assert app.state.v2_persistence.is_meeting_tombstoned("legacy-active-delete") is True
    with pytest.raises(RuntimeError, match="deleted"):
        app.state.asr_live_repository.create(record)
    assert not audio_dir.exists()
    app.state.v2_persistence.close()


def test_app_startup_shadow_migrates_legacy_finals_without_paid_ai_jobs(tmp_path):
    database_path = tmp_path / "meeting_copilot.db"
    legacy_record = {
        "session_id": "legacy-meeting",
        "events": [
            {
                "id": "transcript_final:legacy-segment",
                "event_type": "transcript_final",
                "at_ms": 2_000,
                "payload": {
                    "segment_id": "legacy-segment",
                    "text": "历史会议确认灰度发布。",
                    "normalized_text": "历史会议确认灰度发布。",
                    "start_ms": 1_000,
                    "end_ms": 2_000,
                },
            }
        ],
    }
    with sqlite3.connect(database_path) as connection:
        connection.execute("CREATE TABLE asr_live_sessions (session_id TEXT PRIMARY KEY, record_json TEXT NOT NULL)")
        connection.execute(
            "INSERT INTO asr_live_sessions (session_id, record_json) VALUES (?, ?)",
            ("legacy-meeting", json.dumps(legacy_record, ensure_ascii=False)),
        )

    app = create_app(data_dir=tmp_path)

    assert app.state.v2_migration_report["status"] == "completed"
    snapshot = app.state.v2_persistence.get_snapshot("legacy-meeting")
    assert [segment["normalized_text"] for segment in snapshot["segments"]] == ["历史会议确认灰度发布。"]
    assert snapshot["runtime"]["phase"] == "ended"
    assert app.state.v2_persistence.list_jobs(meeting_id="legacy-meeting") == []
    app.state.v2_persistence.close()


def test_v2_create_history_and_audio_playback_endpoints(tmp_path):
    app = create_app(data_dir=tmp_path)

    with TestClient(app) as client:
        created = client.post(
            "/v2/meetings",
            json={
                "meeting_id": "meeting-created",
                "title": "发布评审",
                "expected_duration_seconds": 60,
            },
        )
        app.state.v2_persistence.record_audio_chunk(
            meeting_id="meeting-created",
            track="microphone",
            epoch=0,
            chunk_seq=0,
            relative_path=("audio_assets/meeting-created/chunks/chunk-00000000.pcm"),
            sha256="a" * 64,
            sample_rate_hz=16_000,
            sample_count=16_000,
            duration_ms=1_000,
            file_size_bytes=32_000,
            now_ms=2_000,
        )
        audio_dir = tmp_path / "audio_assets" / "meeting-created"
        audio_dir.mkdir(parents=True)
        (audio_dir / "audio.wav").write_bytes(b"RIFF-test-audio")

        history = client.get("/v2/meetings")
        audio = client.get("/v2/meetings/meeting-created/audio")
        content = client.get("/v2/meetings/meeting-created/audio/content")

    assert created.status_code == 201
    assert created.json()["meeting"]["title"] == "发布评审"
    assert created.json()["storage_preflight"]["allowed"] is True
    assert history.status_code == 200
    assert history.json()["meetings"][0]["id"] == "meeting-created"
    assert history.json()["meetings"][0]["audio_duration_ms"] == 1_000
    assert audio.status_code == 200
    assert audio.json()["assembled"] is True
    assert audio.json()["playback_url"].endswith("/audio/content")
    assert audio.json()["chunk_count"] == 1
    assert content.status_code == 200
    assert content.headers["content-type"] == "audio/wav"
    assert content.headers["content-disposition"].startswith("inline;")
    assert content.content == b"RIFF-test-audio"


def test_v2_import_audio_creates_ended_meeting_transcript_history_and_playback(
    tmp_path,
    monkeypatch,
):
    audio_buffer = BytesIO()
    with wave.open(audio_buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16_000)
        wav_file.writeframes(b"\x00\x00" * 16_000)

    monkeypatch.setattr(app_module.batch_transcribe, "is_available", lambda: True)
    monkeypatch.setattr(
        app_module.batch_transcribe,
        "transcribe_file_report",
        lambda path, **_kwargs: {
            "text": "接口先恢度百分之五，确认负责人。",
            "raw": {"provider": "funasr"},
            "audio_duration_seconds": 1.0,
            "rtf": 0.05,
        },
    )
    monkeypatch.setattr(app_module.batch_transcribe, "ensure_wav_16k_mono", lambda path: path)

    app = create_app(data_dir=tmp_path)
    persistence = app.state.v2_persistence
    app.state.v2_correction_job_handler_impl = lambda job: {"job_id": job["id"], "called": True}
    app.state.v2_suggestion_job_handler_impl = lambda job: {"job_id": job["id"], "generated_card_count": 0}
    app.state.v2_post_job_handler_impls = {
        "minutes": lambda job: persistence.save_minutes(
            meeting_id=job["meeting_id"],
            job_id=job["id"],
            markdown="# 导入会议复盘\n\n已生成。",
            structured=None,
            degraded=False,
            now_ms=time.time_ns() // 1_000_000,
        ),
        "approach": lambda job: persistence.save_approach_cards(
            meeting_id=job["meeting_id"],
            job_id=job["id"],
            cards=[{"suggestion_text": "确认负责人和回滚条件"}],
            degraded=False,
            now_ms=time.time_ns() // 1_000_000,
        ),
        "index": lambda job: persistence.rebuild_search_document(
            meeting_id=job["meeting_id"],
            job_id=job["id"],
            now_ms=time.time_ns() // 1_000_000,
        ),
    }
    with TestClient(app) as client:
        imported = client.post(
            "/v2/meetings/import-audio",
            files={"file": ("review.wav", audio_buffer.getvalue(), "audio/wav")},
        )
        assert imported.status_code == 202, imported.text
        body = imported.json()
        meeting_id = body["meeting_id"]
        deadline = time.monotonic() + 3
        import_job = None
        while time.monotonic() < deadline:
            import_job = persistence.list_import_jobs(meeting_id=meeting_id)[0]
            jobs = persistence.list_jobs(meeting_id=meeting_id)
            if import_job["status"] == "succeeded" and jobs and all(job["status"] == "succeeded" for job in jobs):
                break
            time.sleep(0.01)
        else:
            raise AssertionError(f"import job/jobs did not complete: {import_job}, {jobs}")
        snapshot = client.get(f"/v2/meetings/{meeting_id}/snapshot")
        history = client.get("/v2/meetings")
        audio = client.get(f"/v2/meetings/{meeting_id}/audio")
        content = client.get(f"/v2/meetings/{meeting_id}/audio/content")

    assert body["source"] == "uploaded_file"
    assert body["provider"] == "local_funasr_batch"
    assert body["import_job"]["status"] == "pending"
    assert body["source_audio"]["source_type"] == "imported_original"
    assert (tmp_path / body["source_audio"]["relative_path"]).read_bytes() == audio_buffer.getvalue()
    assert snapshot.status_code == 200
    assert snapshot.json()["segments"][0]["text"] == "接口先灰度百分之五，确认负责人。"
    assert snapshot.json()["runtime"]["phase"] == "ended"
    assert snapshot.json()["minutes"]["markdown"].startswith("# 导入会议复盘")
    assert snapshot.json()["approach_cards"][0]["suggestion_text"] == "确认负责人和回滚条件"
    assert snapshot.json()["review"]["indexed"] is True
    assert import_job["status"] == "succeeded"
    assert {job["status"] for job in jobs} == {"succeeded"}
    assert history.status_code == 200
    assert history.json()["meetings"][0]["id"] == meeting_id
    assert history.json()["meetings"][0]["has_minutes"] is True
    assert audio.status_code == 200
    assert audio.json()["assembled"] is True
    assert audio.json()["status"] == "saved"
    assert content.status_code == 200
    assert content.headers["content-disposition"].startswith("inline;")
    assert content.content.startswith(b"RIFF")


def test_app_lifecycle_exports_a_sealed_recording_without_blocking_websocket_path(tmp_path):
    app = create_app(data_dir=tmp_path)
    meeting_id = "recording-background-app"
    lease_owner = "capture-integration"
    app.state.v2_persistence.create_meeting(
        meeting_id=meeting_id,
        title="后台录音导出",
        now_ms=1_000,
    )
    app.state.begin_v2_recording(
        meeting_id,
        {"source_type": "browser_live_mic", "sample_rate_hz": 16_000},
        lease_owner=lease_owner,
    )
    writer = RealtimeWavAssetWriter(
        data_dir=tmp_path,
        session_id=meeting_id,
        source_type="browser_live_mic",
        on_chunk_committed=lambda chunk: app.state.record_v2_audio_chunk(
            meeting_id,
            chunk,
            lease_owner=lease_owner,
        ),
    )
    writer.write_float32_pcm(struct.pack("<f", 0.2) * 1_600)
    sealed = writer.seal()
    app.state.seal_v2_recording(
        meeting_id,
        sealed,
        lease_owner=lease_owner,
    )
    audio_path = tmp_path / "audio_assets" / meeting_id / "audio.wav"

    assert not audio_path.exists()
    assert app.state.v2_persistence.list_recording_exports(meeting_id=meeting_id)[0]["status"] == "pending"

    with TestClient(app) as client:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            audio = client.get(f"/v2/meetings/{meeting_id}/audio")
            if audio.json()["assembled"]:
                break
            time.sleep(0.01)
        else:
            raise AssertionError(f"recording export did not finish: {audio.json()}")
        content = client.get(f"/v2/meetings/{meeting_id}/audio/content")

    assert audio.json()["status"] == "saved"
    assert audio.json()["assembled"] is True
    assert audio.json()["exports"][0]["status"] == "succeeded"
    assert content.status_code == 200
    assert content.headers["content-disposition"].startswith("inline;")
    assert content.content.startswith(b"RIFF")


def test_multi_epoch_meeting_audio_content_concatenates_every_continuation(tmp_path):
    app = create_app(data_dir=tmp_path)
    meeting_id = "recording-multi-epoch-playback"
    app.state.v2_persistence.create_meeting(
        meeting_id=meeting_id,
        title="断线续录",
        now_ms=1_000,
    )

    for epoch, value in ((1, 0.1), (2, 0.2)):
        lease_owner = f"capture-{epoch}"
        app.state.begin_v2_recording(
            meeting_id,
            {
                "source_type": "browser_live_mic",
                "track_id": "microphone",
                "epoch": epoch,
                "sample_rate_hz": 16_000,
            },
            lease_owner=lease_owner,
        )
        writer = RealtimeWavAssetWriter(
            data_dir=tmp_path,
            session_id=meeting_id,
            source_type="browser_live_mic",
            track_id="microphone",
            epoch=epoch,
            on_chunk_committed=lambda chunk, owner=lease_owner: app.state.record_v2_audio_chunk(
                meeting_id,
                chunk,
                lease_owner=owner,
            ),
        )
        writer.write_float32_pcm(struct.pack("<f", value) * 1_600)
        app.state.seal_v2_recording(
            meeting_id,
            writer.seal(),
            lease_owner=lease_owner,
        )

    with TestClient(app) as client:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            audio = client.get(f"/v2/meetings/{meeting_id}/audio")
            if audio.json()["assembled"] and audio.json().get("continuous_asset"):
                break
            time.sleep(0.01)
        else:
            raise AssertionError(f"continuous recording did not finish: {audio.json()}")
        content = client.get(f"/v2/meetings/{meeting_id}/audio/content")

    body = audio.json()
    assert body["status"] == "saved"
    assert body["expected_tracks"] == ["microphone"]
    assert body["duration_ms"] == 200
    assert body["continuous_asset"]["kind"] == "continuous"
    assert body["continuous_asset"]["epochs"] == [1, 2]
    assert content.status_code == 200
    with wave.open(BytesIO(content.content), "rb") as replay:
        assert replay.getframerate() == 16_000
        assert replay.getnframes() == 3_200
        frames = replay.readframes(3_200)
    first = struct.unpack_from("<h", frames, 0)[0]
    second = struct.unpack_from("<h", frames, 1_600 * 2)[0]
    assert first == pytest.approx(int(0.1 * 32_767), abs=1)
    assert second == pytest.approx(int(0.2 * 32_767), abs=1)


def test_meeting_audio_expected_tracks_follow_dual_track_preparation(tmp_path):
    app = create_app(data_dir=tmp_path)
    meeting_id = "recording-dual-track-expectation"
    app.state.v2_persistence.create_meeting(
        meeting_id=meeting_id,
        title="双轨会议",
        now_ms=1_000,
    )

    with TestClient(app) as client:
        prepared = client.put(
            f"/v2/meetings/{meeting_id}/preparation",
            json={
                "hotwords": [],
                "input_source": "dual_track",
                "input_device_id": None,
                "input_device_name": "麦克风 + 系统音频",
                "notice_acknowledged": True,
            },
        )
        audio = client.get(f"/v2/meetings/{meeting_id}/audio")

    assert prepared.status_code == 200
    assert audio.status_code == 200
    assert audio.json()["expected_tracks"] == ["microphone", "system_audio"]


def test_app_audio_chunk_callback_persists_native_pcm_source_range(tmp_path):
    app = create_app(data_dir=tmp_path)
    chunk = {
        "source_type": "tauri_system_audio",
        "track_id": "system_audio",
        "epoch": 9,
        "sequence": 0,
        "relative_path": "audio_assets/native-callback/chunks/chunk-00000000.pcm",
        "sha256": "e" * 64,
        "sample_rate_hz": 16_000,
        "sample_count": 80_000,
        "duration_ms": 5_000,
        "file_size_bytes": 320_000,
        "timestamp_ms": 50_000,
        "source_sequence_start": 101,
        "source_sequence_end": 117,
        "source_timestamp_start_ms": 50_000,
        "source_timestamp_end_ms": 54_800,
    }

    persisted = app.state.record_v2_audio_chunk("native-callback", chunk)

    assert persisted["track"] == "system_audio"
    assert persisted["epoch"] == 9
    assert persisted["source_sequence_start"] == 101
    assert persisted["source_sequence_end"] == 117
    assert persisted["source_timestamp_start_ms"] == 50_000
    assert persisted["source_timestamp_end_ms"] == 54_800
    assert app.state.v2_persistence.list_audio_chunks("native-callback") == [persisted]
