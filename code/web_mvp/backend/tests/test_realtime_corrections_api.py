from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier, Event
import time

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from meeting_copilot_web_mvp import app as app_module, asr_correct, asr_stream, llm_service
from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.sqlite_repository import SqliteAsrLiveSessionRepository


class _CorrectionRecognizer:
    provider = "test_contract_realtime_asr"
    provider_mode = "real"
    is_mock = False
    fallback_used = False
    degradation_reasons = []

    def __init__(self, session_id: str, text: str):
        self.session_id = session_id
        self.text = text
        self._seq = 0

    def recognize_chunk(self, pcm):
        self._seq += 1
        return [
            {
                "event_type": "final",
                "segment_id": "corr_seg_1",
                "text": self.text,
                "start_ms": 0,
                "end_ms": self._seq * 300,
                "confidence": 0.92,
            }
        ]

    def finalize(self):
        return []


class _TwoSegmentCorrectionRecognizer(_CorrectionRecognizer):
    def recognize_chunk(self, pcm):
        return [
            {
                "event_type": "final",
                "segment_id": "corr_seg_1",
                "text": "接口先恢度百分之五。",
                "start_ms": 0,
                "end_ms": 300,
                "confidence": 0.92,
            },
            {
                "event_type": "final",
                "segment_id": "corr_seg_2",
                "text": "第二个接口先恢度百分之五。",
                "start_ms": 300,
                "end_ms": 600,
                "confidence": 0.92,
            },
        ]


def _configure_llm(monkeypatch):
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://gw.example")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "gpt-5.5")
    monkeypatch.delenv("LLM_GATEWAY_CORRECTION_MODEL", raising=False)
    monkeypatch.setenv("LLM_GATEWAY_PROVIDER_LABEL", "team_gateway")
    monkeypatch.delenv("LLM_GATEWAY_IS_MOCK", raising=False)
    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "1")
    monkeypatch.setenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", "1")


def _start_live_session(monkeypatch, client: TestClient, session_id: str, text: str):
    monkeypatch.setattr(asr_stream, "get_recognizer", lambda sid: _CorrectionRecognizer(sid, text))
    websocket = client.websocket_connect(f"/live/asr/stream/ws/{session_id}?audio_source=browser_live_mic")
    ws = websocket.__enter__()
    ws.send_bytes(b"\x00" * 3200)
    event = json.loads(ws.receive_text())
    assert event["event_type"] == "final"
    return websocket, ws


def _receive_final_events(ws, count: int):
    finals = []
    while len(finals) < count:
        event = json.loads(ws.receive_text())
        if event.get("event_type") == "final":
            finals.append(event)
    return finals


def _enable_l2(client: TestClient) -> None:
    settings = client.get("/settings").json()
    settings["asr"]["l2_correction_enabled"] = True
    assert client.patch("/settings", json=settings).status_code == 200


def test_run_once_fails_closed_before_provider_for_zero_correction_rate(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "0")
    provider_calls: list[str] = []

    def correct(raw, _config, **_kwargs):
        provider_calls.append(raw)
        return raw, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    client = TestClient(create_app(data_dir=tmp_path), raise_server_exceptions=False)
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction-zero-rate",
        "接口先灰度百分之五。",
    )
    try:
        response = client.post(
            "/live/asr/sessions/correction-zero-rate/realtime-corrections/run-once",
            json={"force": True},
        )

        assert response.status_code == 503
        assert response.json()["detail"] == {
            "error": "correction_provider_rates_not_configured",
            "purpose": "realtime_transcript_correction",
            "pricingMode": "metered",
        }
        assert provider_calls == []
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_run_once_explicit_unmetered_allows_correction_without_rates(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    monkeypatch.setenv("LLM_CORRECTION_PRICING_MODE", "unmetered")
    monkeypatch.setenv("LLM_PROMPT_CNY_PER_1M_TOKENS", "0")
    monkeypatch.setenv("LLM_COMPLETION_CNY_PER_1M_TOKENS", "0")
    provider_calls: list[str] = []

    def correct(raw, _config, **_kwargs):
        provider_calls.append(raw)
        return raw, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    client = TestClient(create_app(data_dir=tmp_path), raise_server_exceptions=False)
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction-unmetered",
        "接口先灰度百分之五。",
    )
    try:
        response = client.post(
            "/live/asr/sessions/correction-unmetered/realtime-corrections/run-once",
            json={"force": True},
        )

        assert response.status_code == 200, response.text
        assert response.json()["called"] is True
        assert provider_calls == ["接口先灰度百分之五。"]
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_realtime_correction_allows_persisted_finals_after_stream_tail_interrupt():
    record = {
        "session_id": "interrupted-final",
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "provider": "funasr_realtime",
        "provider_mode": "real",
        "is_mock": False,
        "input_source": "browser_live_mic",
        "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False,
        "degradation_reasons": ["stream_interrupted"],
        "events": [
            {
                "event_type": "transcript_final",
                "payload": {
                    "segment_id": "segment-1",
                    "text": "已经持久化的会议文字。",
                },
            }
        ],
    }

    assert app_module._realtime_correction_blockers(record) == []


def test_realtime_correction_allows_persisted_final_after_boundary_ack_timeout():
    record = {
        "session_id": "boundary-timeout-final",
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "provider": "funasr_realtime",
        "provider_mode": "real",
        "is_mock": False,
        "input_source": "browser_live_mic",
        "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False,
        "degradation_reasons": ["funasr_boundary_ack_timeout"],
        "events": [
            {
                "event_type": "transcript_final",
                "payload": {
                    "segment_id": "segment-1",
                    "text": "已经由离线 refiner 持久化的会议正文。",
                },
            }
        ],
    }

    assert app_module._realtime_correction_blockers(record) == []


def test_silent_dual_track_diagnostic_does_not_block_valid_other_track_final():
    record = {
        "session_id": "silent-microphone-valid-system-audio",
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "provider": "funasr_realtime",
        "provider_mode": "real",
        "is_mock": False,
        "input_source": "browser_live_mic",
        "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False,
        "degradation_reasons": ["asr_no_final"],
        "events": [
            {
                "event_type": "transcript_final",
                "payload": {
                    "segment_id": "system-audio-segment-1",
                    "text": "系统音轨已经产生可用的会议正文。",
                    "source_track": "system_audio",
                },
            }
        ],
    }

    assert app_module._realtime_correction_blockers(record) == []
    app_module._ensure_enabled_llm_allowed(
        record,
        allow_non_acceptance_execution=False,
    )


def test_asr_no_final_still_blocks_when_the_entire_meeting_has_no_final():
    record = {
        "session_id": "all-tracks-empty",
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "provider": "funasr_realtime",
        "provider_mode": "real",
        "is_mock": False,
        "input_source": "browser_live_mic",
        "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False,
        "degradation_reasons": ["asr_no_final"],
        "events": [],
    }

    blockers = app_module._realtime_correction_blockers(record)
    assert "degraded_asr_session" in blockers
    assert "asr_final_missing" in blockers
    assert "asr_transcript_empty" in blockers
    with pytest.raises(HTTPException, match="asr_final_missing"):
        app_module._ensure_enabled_llm_allowed(
            record,
            allow_non_acceptance_execution=False,
        )


def test_online_only_resource_policy_is_audited_without_blocking_correction_or_llm():
    record = {
        "session_id": "online-only-policy-final",
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "provider": "funasr_realtime",
        "provider_mode": "real",
        "is_mock": False,
        "input_source": "browser_live_mic",
        "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False,
        "degradation_reasons": [asr_stream.ONLINE_ONLY_REFINEMENT_REASON],
        "events": [
            {
                "event_type": "transcript_final",
                "payload": {
                    "segment_id": "segment-1",
                    "text": (
                        "checkout-service周五晚上灰度百分之十先看error_rate和P99"
                        "如果指标异常我们暂停扩量但回滚脚本还没有准备好，"
                        "先确认owner和监控阈值。"
                    ),
                },
            }
        ],
    }

    # The policy is auditable, but it is not an ASR safety failure. Both
    # correction and ordinary enabled LLM derivations may use this final.
    assert app_module._realtime_correction_blockers(record) == []
    app_module._ensure_enabled_llm_allowed(
        record,
        allow_non_acceptance_execution=False,
    )


def test_realtime_correction_does_not_bypass_real_asr_quality_blocker():
    bad_text = (
        "下能脱稿画出a卷的全链路能说出每一个组件的位置和作用被属黑准的主循环"
        "request到contest xt moden downtwo calling to methoc ine ofdel背熟midiwell"
        "le的六值和位置背书三三状态一个短期机一个常见机一外一个任务状态"
    )
    record = {
        "session_id": "online-only-policy-unsafe-final",
        "source": "live_asr_stream",
        "trace_kind": "live_event",
        "provider": "funasr_realtime",
        "provider_mode": "real",
        "is_mock": False,
        "input_source": "browser_live_mic",
        "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False,
        "degradation_reasons": [
            asr_stream.ONLINE_ONLY_REFINEMENT_REASON,
            "asr_semantic_quality_blocked",
        ],
        "events": [
            {
                "event_type": "transcript_final",
                "payload": {
                    "segment_id": "segment-1",
                    "text": bad_text,
                },
            }
        ],
    }

    blockers = app_module._realtime_correction_blockers(record)
    assert "asr_semantic_quality_blocked" in blockers
    assert "degraded_asr_session" in blockers


def test_realtime_correction_executes_with_online_only_resource_policy_bypass(
    monkeypatch,
    tmp_path,
):
    _configure_llm(monkeypatch)
    calls = []

    def correct(raw, cfg, **kwargs):
        del cfg, kwargs
        calls.append(raw)
        return (
            raw.replace("百分之五", "5%").replace("百分之零点一", "0.1%"),
            {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            False,
        )

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_online_only_policy",
        "接口先恢度百分之五，如果错误率超过百分之零点一就回滚，张三今天补回滚脚本并确认监控阈值。",
    )
    try:
        client.app.state.asr_live_repository.update(
            "correction_online_only_policy",
            lambda latest: {
                **latest,
                "degradation_reasons": [asr_stream.ONLINE_ONLY_REFINEMENT_REASON],
            },
        )
        before = client.get(
            "/live/asr/sessions/correction_online_only_policy/events"
        ).json()
        assert before["event_source"]["degradation_reasons"] == [
            asr_stream.ONLINE_ONLY_REFINEMENT_REASON
        ]
        assert "degraded_asr_session" not in before["event_source"]["acceptance_blockers"]
        assert before["event_source"]["acceptance_eligible"] is True

        response = client.post(
            "/live/asr/sessions/correction_online_only_policy/realtime-corrections/run-once",
            json={"force": True},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["called"] is True
        assert body["revision_count"] == 1, body
        assert len(calls) == 1

        after = client.get(
            "/live/asr/sessions/correction_online_only_policy/events"
        ).json()
        assert after["event_source"]["acceptance_eligible"] is True
        assert "degraded_asr_session" not in after["event_source"]["acceptance_blockers"]
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_realtime_correction_setting_fails_closed_before_provider_and_updates_existing_session(
    monkeypatch,
    tmp_path,
):
    _configure_llm(monkeypatch)
    config_calls = []
    provider_calls = []

    def disabled_config(cls):
        config_calls.append("from_env")
        return None

    monkeypatch.setattr(
        asr_correct,
        "correct_transcript",
        lambda raw, cfg, **kwargs: provider_calls.append(raw),
    )
    client = TestClient(create_app(data_dir=tmp_path))
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_dynamic_setting",
        "接口先灰度 5%，如果错误率超过 0.1% 就回滚，owner 张三今天补 SLO 看板。",
    )
    try:
        disabled_settings = client.get("/settings").json()
        disabled_settings["asr"]["l2_correction_enabled"] = False
        assert client.patch("/settings", json=disabled_settings).status_code == 200
        monkeypatch.setattr(
            llm_service.LlmConfig,
            "from_env",
            classmethod(disabled_config),
        )
        disabled = client.post(
            "/live/asr/sessions/correction_dynamic_setting/realtime-corrections/run-once",
            json={"force": True},
        )

        assert disabled.status_code == 200
        assert disabled.json()["called"] is False
        assert disabled.json()["gate"] == {
            "eligible": False,
            "reason": "disabled_by_setting",
            "policy_version": "realtime-transcript-correction.v1",
        }
        assert "error" not in disabled.json()
        assert config_calls == []
        assert provider_calls == []

        enabled_settings = client.get("/settings").json()
        enabled_settings["asr"]["l2_correction_enabled"] = True
        assert client.patch("/settings", json=enabled_settings).status_code == 200
        config = llm_service.LlmConfig(
            base_url="https://gw.example",
            api_key="sk-test",
            model="gpt-5.5",
        )
        monkeypatch.setattr(
            llm_service.LlmConfig,
            "from_env",
            classmethod(lambda cls: config_calls.append("from_env") or config),
        )
        monkeypatch.setattr(
            asr_correct,
            "correct_transcript",
            lambda raw, cfg, **kwargs: (
                provider_calls.append(raw) or raw,
                {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                False,
            ),
        )

        enabled = client.post(
            "/live/asr/sessions/correction_dynamic_setting/realtime-corrections/run-once",
            json={"force": True},
        )

        assert enabled.status_code == 200
        assert enabled.json()["called"] is True
        assert config_calls == ["from_env"]
        assert len(provider_calls) == 1
        assert "接口先灰度 5%" in provider_calls[0]
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_realtime_correction_gate_closed_makes_zero_llm_calls(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    calls = []
    monkeypatch.setattr(asr_correct, "correct_transcript", lambda raw, cfg, **kwargs: calls.append(raw))
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_gate_closed",
        "接口先恢度百分之五，如果错误率超过百分之零点一就回滚。",
    )
    try:
        response = client.post(
            "/live/asr/sessions/correction_gate_closed/realtime-corrections/run-once",
            json={"force": False},
        )
        assert response.status_code == 200
        assert response.json()["called"] is False
        assert response.json()["gate"]["reason"] == "batch_gate_closed"
        assert response.json()["transcript_revisions"] == []
        assert calls == []
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_realtime_correction_interval_opens_without_new_asr_event(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    now_seconds = {"value": 1_000.0}
    monkeypatch.setattr(app_module.time, "time", lambda: now_seconds["value"])
    calls = []

    def correct(raw, cfg, **kwargs):
        calls.append(raw)
        return raw.replace("恢度", "灰度"), {"total_tokens": 3}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_interval",
        "接口先恢度百分之五，如果错误率超过百分之零点一就回滚。",
    )
    try:
        first = client.post(
            "/live/asr/sessions/correction_interval/realtime-corrections/run-once",
            json={"force": False},
        )
        assert first.status_code == 200
        assert first.json()["called"] is False
        assert first.json()["gate"]["retry_after_ms"] == 15_000

        now_seconds["value"] += 30.0
        second = client.post(
            "/live/asr/sessions/correction_interval/realtime-corrections/run-once",
            json={"force": False},
        )

        assert second.status_code == 200
        assert second.json()["called"] is True
        assert second.json()["gate"]["reason"] == "min_interval_reached"
        assert len(calls) == 1
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_realtime_correction_force_calls_once_and_persists_revision(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    calls = []

    def correct(raw, cfg, **kwargs):
        calls.append(raw)
        persisted = SqliteAsrLiveSessionRepository(tmp_path).get("correction_force")
        reservation = persisted["realtime_transcript_correction"]["reservation"]
        assert reservation["status"] == "reserved"
        assert reservation["segment_ids"] == ["corr_seg_1"]
        assert reservation["started_at_ms"] > 0
        assert reservation["lease_expires_at_ms"] > reservation["started_at_ms"]
        assert reservation["retry_count"] == 0
        assert reservation["batch_id"]
        corrected = raw.replace("灰度百分之五", "灰度 5%").replace("百分之零点一", "0.1%")
        corrected = corrected.replace("错误率超过0.1%就", "错误率超过 0.1% 就")
        return (
            corrected,
            {
                "prompt_tokens": 20,
                "completion_tokens": 10,
                "total_tokens": 30,
            },
            False,
        )

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_force",
        "接口先恢度百分之五，如果错误率超过百分之零点一就回滚。",
    )
    try:
        response = client.post(
            "/live/asr/sessions/correction_force/realtime-corrections/run-once",
            json={"force": True},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["called"] is True
        assert body["gate"]["reason"] == "forced"
        assert body["revision_count"] == 1
        assert len(body["transcript_revisions"]) == 1
        assert len(calls) == 1
        assert "sk-test" not in response.text
        assert "gw.example" not in response.text

        fetched = client.get("/live/asr/sessions/correction_force/events").json()
        revisions = [event for event in fetched["events"] if event.get("event_type") == "transcript_revision"]
        assert len(revisions) == 1
        assert revisions[0]["payload"]["text"] == "接口先灰度 5%，如果错误率超过 0.1% 就回滚。"
        correction_status = fetched["realtime_transcript_correction"]
        assert correction_status["status"] == "completed"
        assert correction_status["reservation"]["status"] == "completed"
        assert len(correction_status["batch_audits"]) == 1
        audit = correction_status["batch_audits"][0]
        assert audit["usage"]["total_tokens"] == 30
        assert audit["provider"] == "team_gateway"
        assert audit["model"] == "gpt-5.5"
        assert audit["purpose"] == "realtime_transcript_correction"
        assert audit["degraded"] is False
        assert audit["fallback"] is True
        assert audit["retry"] is False
        assert audit["status"] == "completed"
        assert revisions[0]["payload"]["correction"] == {
            "policy_version": "realtime-transcript-correction.v1",
            "source": "fallback_batch",
            "batch_id": audit["batch_id"],
        }
        transcript_export = client.get("/live/asr/sessions/correction_force/transcript.txt")
        assert transcript_export.status_code == 200
        assert "接口先灰度 5%，如果错误率超过 0.1% 就回滚。" in transcript_export.text
        assert "百分之零点一" not in transcript_export.text
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_multi_segment_fallback_records_usage_once_in_batch_audit(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    monkeypatch.setattr(
        asr_stream,
        "get_recognizer",
        lambda sid: _TwoSegmentCorrectionRecognizer(sid, "unused"),
    )

    def correct(raw, cfg, **kwargs):
        return (
            raw.replace("灰度百分之五", "灰度 5%")
            .replace("百分之零点一", "0.1%")
            .replace("超过0.1%就", "超过 0.1% 就"),
            {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            False,
        )

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    websocket = client.websocket_connect("/live/asr/stream/ws/correction_multi_batch?audio_source=browser_live_mic")
    ws = websocket.__enter__()
    ws.send_bytes(b"\x00" * 3200)
    assert len(_receive_final_events(ws, 2)) == 2
    try:
        response = client.post(
            "/live/asr/sessions/correction_multi_batch/realtime-corrections/run-once",
            json={"force": True},
        )

        assert response.status_code == 200
        assert response.json()["revision_count"] == 2
        fetched = client.get("/live/asr/sessions/correction_multi_batch/events").json()
        revisions = [event for event in fetched["events"] if event.get("event_type") == "transcript_revision"]
        audits = fetched["realtime_transcript_correction"]["batch_audits"]
        assert len(revisions) == 2
        assert len(audits) == 1
        assert audits[0]["segment_ids"] == ["corr_seg_1", "corr_seg_2"]
        assert audits[0]["usage"] == {
            "prompt_tokens": 20,
            "completion_tokens": 10,
            "total_tokens": 30,
        }
        assert {revision["payload"]["correction"]["batch_id"] for revision in revisions} == {audits[0]["batch_id"]}
        assert all("usage" not in revision["payload"]["correction"] for revision in revisions)
    finally:
        ws.send_text("END")
        websocket.__exit__(None, None, None)


def test_partial_correction_keeps_accepted_revision_and_reports_rejected_segment(
    monkeypatch,
    tmp_path,
):
    _configure_llm(monkeypatch)

    def correct(raw, cfg, **kwargs):
        del cfg
        first_marker = "<<<MC_SEGMENT:0001:corr_seg_1>>>"
        second_marker = "<<<MC_SEGMENT:0002:corr_seg_2>>>"
        if first_marker not in raw:
            assert "灰度" in kwargs["read_only_context"]
            return "完全不同的事实。", {"total_tokens": 3}, False
        first = raw.split(first_marker, 1)[1].split("<<<MC_END:0001>>>", 1)[0].strip()
        return (
            "\n".join(
                [
                    first_marker,
                    first.replace("恢度", "灰度").replace("百分之五", "5%"),
                    "<<<MC_END:0001>>>",
                    second_marker,
                    "完全不同的事实。",
                    "<<<MC_END:0002>>>",
                ]
            ),
            {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            False,
        )

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    monkeypatch.setattr(
        asr_stream,
        "get_recognizer",
        lambda sid: _TwoSegmentCorrectionRecognizer(sid, "unused"),
    )
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    websocket = client.websocket_connect("/live/asr/stream/ws/correction_partial_batch?audio_source=browser_live_mic")
    ws = websocket.__enter__()
    ws.send_bytes(b"\x00" * 3200)
    assert len(_receive_final_events(ws, 2)) == 2
    try:
        response = client.post(
            "/live/asr/sessions/correction_partial_batch/realtime-corrections/run-once",
            json={"force": True},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["revision_count"] == 1
        assert body["status"]["status"] == "partially_completed"
        assert body["status"]["revised_segment_ids"] == ["corr_seg_1"]
        assert body["status"]["rejected_segment_ids"] == ["corr_seg_2"]
        fetched = client.get("/live/asr/sessions/correction_partial_batch/events").json()
        audit = fetched["realtime_transcript_correction"]["batch_audits"][0]
        assert audit["status"] == "partially_completed"
        assert audit["rejection_reasons"] == {"corr_seg_2": "length_ratio_out_of_bounds"}
        rejected = client.post(
            "/live/asr/sessions/correction_partial_batch/realtime-corrections/run-once",
            json={"force": True},
        ).json()
        assert rejected["status"]["status"] == "partially_completed"
        assert rejected["status"]["batch_audits"][-1]["status"] == "rejected"
        assert rejected["status"]["terminal_failed_segment_ids"] == ["corr_seg_2"]
    finally:
        ws.send_text("END")
        websocket.__exit__(None, None, None)


def test_provider_failure_commits_reservation_and_single_batch_audit(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)

    def fail(raw, cfg, **kwargs):
        persisted = SqliteAsrLiveSessionRepository(tmp_path).get("correction_provider_failure")
        assert persisted["realtime_transcript_correction"]["reservation"]["status"] == "reserved"
        raise RuntimeError("provider unavailable at https://private.example/v1?api_key=sk-secret")

    monkeypatch.setattr(asr_correct, "correct_transcript", fail)
    client = TestClient(create_app(data_dir=tmp_path), raise_server_exceptions=False)
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_provider_failure",
        "接口先灰度百分之五。",
    )
    try:
        response = client.post(
            "/live/asr/sessions/correction_provider_failure/realtime-corrections/run-once",
            json={"force": True},
        )

        assert response.status_code == 502
        assert response.json()["detail"] == {
            "error_code": "realtime_correction_provider_failed",
            "message": "Realtime correction provider request failed",
        }
        assert "private.example" not in response.text
        assert "sk-secret" not in response.text
        fetched = client.get("/live/asr/sessions/correction_provider_failure/events").json()
        status = fetched["realtime_transcript_correction"]
        assert status["reservation"]["status"] == "provider_failed"
        assert len(status["batch_audits"]) == 1
        assert status["batch_audits"][0]["status"] == "provider_failed"
        assert status["batch_audits"][0]["usage"] == {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        assert status["batch_audits"][0]["error_code"] == "realtime_correction_provider_failed"
        assert status["batch_audits"][0]["provider"] == "team_gateway"
        assert status["batch_audits"][0]["model"] == "gpt-5.5"
        assert status["batch_audits"][0]["purpose"] == "realtime_transcript_correction"
        assert status["batch_audits"][0]["degraded"] is True
        assert status["batch_audits"][0]["fallback"] is True
        assert status["batch_audits"][0]["retry"] is False
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_real_correction_client_failure_uses_502_audit_instead_of_rejected_original(
    monkeypatch,
    tmp_path,
):
    _configure_llm(monkeypatch)
    monkeypatch.setattr(llm_service.time, "sleep", lambda *a: None)
    calls = []

    class FailingClient:
        def post_json(self, url, headers, body, timeout):
            calls.append(body)
            raise llm_service.LlmProviderHttpError(401, provider_code="INVALID_API_KEY")

    monkeypatch.setattr(asr_correct, "HttpxLlmClient", FailingClient)
    client = TestClient(create_app(data_dir=tmp_path), raise_server_exceptions=False)
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_real_client_failure",
        "接口先灰度百分之五。",
    )
    try:
        response = client.post(
            "/live/asr/sessions/correction_real_client_failure/realtime-corrections/run-once",
            json={"force": True},
        )

        assert response.status_code == 502
        assert response.json()["detail"] == {
            "error_code": "realtime_correction_provider_failed",
            "message": "Realtime correction provider request failed",
        }
        assert "private.example" not in response.text
        assert "sk-secret" not in response.text
        assert len(calls) == 1
        fetched = client.get("/live/asr/sessions/correction_real_client_failure/events").json()
        status = fetched["realtime_transcript_correction"]
        assert status["status"] == "provider_failed_terminal"
        assert status["terminal_failed_segment_ids"] == ["corr_seg_1"]
        assert status["reservation"]["status"] == "provider_failed"
        assert status.get("rejected_segment_ids", []) == []
        assert not any(event.get("event_type") == "transcript_revision" for event in fetched["events"])
        assert [audit["status"] for audit in status["batch_audits"]] == ["provider_failed"]
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_durable_correction_second_attempt_retries_once_failed_provider_segment(
    monkeypatch,
    tmp_path,
):
    _configure_llm(monkeypatch)
    monkeypatch.setattr(llm_service.time, "sleep", lambda *a: None)
    calls = []

    class FailingClient:
        def post_json(self, url, headers, body, timeout):
            calls.append(body)
            raise llm_service.LlmProviderTransportError("transport")

    monkeypatch.setattr(asr_correct, "HttpxLlmClient", FailingClient)
    app = create_app(data_dir=tmp_path)
    client = TestClient(app, raise_server_exceptions=False)
    _enable_l2(client)
    long_final = (
        "接口先灰度百分之五，如果错误率超过百分之零点一就回滚，"
        "负责人今天补齐监控看板和告警阈值，并确认发布窗口与回滚脚本。"
        "上线前还要完成容量检查、数据库备份演练和依赖服务健康检查。"
    )
    assert len(long_final) >= 80
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "durable_correction_provider_retry",
        long_final,
    )
    try:
        persistence = app.state.v2_persistence
        job = persistence.list_jobs(
            meeting_id="durable_correction_provider_retry",
            lane="correction",
        )[0]

        with pytest.raises(HTTPException) as first_failure:
            app.state.v2_correction_job_handler_impl({**job, "attempts": 1})
        with pytest.raises(HTTPException) as second_failure:
            app.state.v2_correction_job_handler_impl({**job, "attempts": 2})

        assert first_failure.value.status_code == 502
        assert second_failure.value.status_code == 502
        assert getattr(first_failure.value, "retryable", True) is True
        assert getattr(second_failure.value, "retryable", True) is False
        assert len(calls) == 2
        fetched = client.get("/live/asr/sessions/durable_correction_provider_retry/events").json()
        status = fetched["realtime_transcript_correction"]
        assert status["failure_counts"] == {"corr_seg_1": 2}
        assert status["terminal_failed_segment_ids"] == ["corr_seg_1"]
        assert status.get("rejected_segment_ids", []) == []
        assert [audit["retry"] for audit in status["batch_audits"]] == [False, True]
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_provider_failure_consumes_segment_budget_after_one_retry(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    calls = []

    def fail(raw, cfg, **kwargs):
        calls.append(raw)
        raise llm_service.LlmProviderTransportError("transport")

    monkeypatch.setattr(asr_correct, "correct_transcript", fail)
    client = TestClient(create_app(data_dir=tmp_path), raise_server_exceptions=False)
    _enable_l2(client)
    context, ws = _start_live_session(
        monkeypatch,
        client,
        "correction_provider_retry_budget",
        "接口先灰度百分之五。",
    )
    try:
        first = client.post(
            "/live/asr/sessions/correction_provider_retry_budget/realtime-corrections/run-once",
            json={"force": True},
        )
        second = client.post(
            "/live/asr/sessions/correction_provider_retry_budget/realtime-corrections/run-once",
            json={"force": True},
        )
        third = client.post(
            "/live/asr/sessions/correction_provider_retry_budget/realtime-corrections/run-once",
            json={"force": True},
        )

        assert first.status_code == 502
        assert second.status_code == 502
        assert third.status_code == 200
        assert third.json()["called"] is False
        assert third.json()["gate"]["reason"] == "no_unrevised_final"
        assert len(calls) == 2
        status = client.get("/live/asr/sessions/correction_provider_retry_budget/events").json()[
            "realtime_transcript_correction"
        ]
        assert status["failure_counts"] == {"corr_seg_1": 2}
        assert status["failed_segment_ids"] == ["corr_seg_1"]
        assert status["terminal_failed_segment_ids"] == ["corr_seg_1"]
        assert status["processed_segment_ids"] == ["corr_seg_1"]
        assert [audit["retry"] for audit in status["batch_audits"]] == [False, True]
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_two_app_instances_atomically_claim_one_realtime_correction_batch(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    provider_entered = Event()
    release_provider = Event()
    calls = []

    def correct(raw, cfg, **kwargs):
        calls.append(raw)
        provider_entered.set()
        assert release_provider.wait(timeout=3)
        return raw.replace("灰度百分之五", "灰度 5%"), {"total_tokens": 1}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    first_client = TestClient(create_app(data_dir=tmp_path), raise_server_exceptions=False)
    second_client = TestClient(create_app(data_dir=tmp_path), raise_server_exceptions=False)
    _enable_l2(first_client)
    context, ws = _start_live_session(
        monkeypatch,
        first_client,
        "correction_atomic_claim",
        "接口先灰度百分之五。",
    )
    original_get = SqliteAsrLiveSessionRepository.get
    stale_read_barrier = Barrier(2)
    synchronized_reads = {"count": 0}

    def synchronized_get(repo, session_id):
        record = original_get(repo, session_id)
        if session_id == "correction_atomic_claim" and synchronized_reads["count"] < 2:
            synchronized_reads["count"] += 1
            stale_read_barrier.wait(timeout=3)
        return record

    monkeypatch.setattr(SqliteAsrLiveSessionRepository, "get", synchronized_get)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(
                first_client.post,
                "/live/asr/sessions/correction_atomic_claim/realtime-corrections/run-once",
                json={"force": True},
            )
            second_future = pool.submit(
                second_client.post,
                "/live/asr/sessions/correction_atomic_claim/realtime-corrections/run-once",
                json={"force": True},
            )
            assert provider_entered.wait(timeout=2)
            time.sleep(0.1)
            calls_before_release = list(calls)
            release_provider.set()
            responses = [first_future.result(timeout=5), second_future.result(timeout=5)]

        assert len(calls_before_release) == 1
        assert len(calls) == 1
        assert sorted(response.json()["called"] for response in responses) == [False, True]
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_ambiguous_batch_is_rejected_then_each_target_is_corrected_separately(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    calls = []

    def correct(raw, cfg, **kwargs):
        calls.append(raw)
        if len(calls) == 1:
            return "接口先灰度百分之五。", {"total_tokens": 3}, False
        return raw.replace("百分之五", "5%"), {"total_tokens": 3}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", correct)
    monkeypatch.setattr(
        asr_stream, "get_recognizer", lambda sid: _TwoSegmentCorrectionRecognizer(sid, "unused"),
    )
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context = client.websocket_connect(
        "/live/asr/stream/ws/correction_mapping_reject?audio_source=browser_live_mic",
    )
    ws = context.__enter__()
    try:
        ws.send_bytes(b"\x00" * 3200)
        assert len(_receive_final_events(ws, 2)) == 2
        route = "/live/asr/sessions/correction_mapping_reject/realtime-corrections/run-once"
        response = client.post(route, json={"force": True})
        assert response.status_code == 200
        body = response.json()
        assert body["called"] is True
        assert body["revision_count"] == 0
        assert body["status"]["status"] == "mapping_rejected"
        assert body["status"]["rejection_reasons"] == {
            "corr_seg_1": "batch_mapping_invalid", "corr_seg_2": "batch_mapping_invalid",
        }
        fetched = client.get("/live/asr/sessions/correction_mapping_reject/events").json()
        assert not any(event.get("event_type") == "transcript_revision" for event in fetched["events"])
        for segment_id, original in [
            ("corr_seg_1", "接口先灰度百分之五。"),
            ("corr_seg_2", "第二个接口先灰度百分之五。"),
        ]:
            repaired = client.post(route, json={"force": True}).json()
            assert repaired["gate"]["segment_ids"] == [segment_id]
            assert calls[-1] == original
            revision, = repaired["transcript_revisions"]
            assert revision["payload"]["supersedes_segment_id"] == segment_id
            assert revision["payload"]["text"] == original.replace("百分之五", "5%")
        assert client.post(route, json={"force": True}).json()["called"] is False
        assert len(calls) == 3
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_rejected_correction_is_not_processed_and_gets_one_forced_retry(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    calls = []

    def unchanged(raw, cfg, **kwargs):
        calls.append(raw)
        return raw.replace("接口先灰度五趴。", "完全不同的事实。"), {"total_tokens": 2}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", unchanged)
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(monkeypatch, client, "correction_retry", "接口先灰度五趴。")
    try:
        first = client.post(
            "/live/asr/sessions/correction_retry/realtime-corrections/run-once",
            json={"force": True},
        ).json()
        second = client.post(
            "/live/asr/sessions/correction_retry/realtime-corrections/run-once",
            json={"force": True},
        ).json()
        third = client.post(
            "/live/asr/sessions/correction_retry/realtime-corrections/run-once",
            json={"force": True},
        ).json()

        assert first["status"]["status"] == "correction_rejected"
        assert first["status"]["rejection_reasons"] == {"corr_seg_1": "meeting_fact_changed"}
        assert "corr_seg_1" not in first["status"].get("processed_segment_ids", [])
        assert second["called"] is True
        assert third["called"] is False
        assert third["gate"]["reason"] == "no_unrevised_final"
        assert len(calls) == 2
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_format_only_correction_is_a_successful_noop_without_paid_retry(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    calls = []

    def formatting(raw, cfg, **kwargs):
        calls.append(raw)
        return raw.replace("先核对材料", "先核对材料。"), {"total_tokens": 2}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", formatting)
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(monkeypatch, client, "correction_format_only", "先核对材料")
    try:
        route = "/live/asr/sessions/correction_format_only/realtime-corrections/run-once"
        first = client.post(route, json={"force": True}).json()
        second = client.post(route, json={"force": True}).json()
        assert first["status"]["status"] == "no_revision_needed"
        assert first["no_revision_segment_ids"] == ["corr_seg_1"]
        assert first["status"].get("failed_segment_ids", []) == []
        assert second["called"] is False
        assert len(calls) == 1
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_unchanged_success_is_processed_without_paid_stop_retry(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    calls = []

    def unchanged_success(raw, cfg, **kwargs):
        calls.append(raw)
        return raw, {"total_tokens": 2}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", unchanged_success)
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(monkeypatch, client, "correction_no_change", "接口先灰度五趴。")
    try:
        first = client.post(
            "/live/asr/sessions/correction_no_change/realtime-corrections/run-once",
            json={"force": True},
        ).json()
        second = client.post(
            "/live/asr/sessions/correction_no_change/realtime-corrections/run-once",
            json={"force": True},
        ).json()

        assert first["status"]["status"] == "no_revision_needed"
        assert first["no_revision_segment_ids"] == ["corr_seg_1"]
        assert "corr_seg_1" in first["status"]["processed_segment_ids"]
        assert second["called"] is False
        assert second["gate"]["reason"] == "no_unrevised_final"
        assert len(calls) == 1
    finally:
        ws.send_text("END")
        context.__exit__(None, None, None)


def test_llm_session_lock_is_released_and_removed_after_request(monkeypatch, tmp_path):
    _configure_llm(monkeypatch)
    app = create_app(data_dir=tmp_path)
    client = TestClient(app)
    response = client.post(
        "/live/asr/sessions/missing/realtime-corrections/run-once",
        json={"force": False},
    )

    assert response.status_code == 404
    assert app.state.llm_session_locks == {}


def test_realtime_correction_request_rejects_unknown_fields(tmp_path):
    client = TestClient(create_app(data_dir=tmp_path))
    response = client.post(
        "/live/asr/sessions/missing/realtime-corrections/run-once",
        json={"force": False, "api_key": "must-not-be-accepted"},
    )

    assert response.status_code == 422


def test_semantic_quality_blocker_is_recovered_before_formal_suggestion(
    monkeypatch,
    tmp_path,
):
    _configure_llm(monkeypatch)
    raw_text = (
        "这次check acout out service周五晚上灰度百分之十先看ror rate和p九九b"
        "如果指标异常我们暂停扩量但回滚脚本还没有在凌晨older ker消消堆堆积"
        "lag最高到了八万告警延迟了六分钟临时扩容已经止血根因可能是库存。"
        "reqzzxqv noizzz qqqq"
    )
    corrected_text = (
        "这次 checkout 服务周五晚上灰度百分之十，先看 error rate 和 P99，"
        "如果指标异常我们暂停扩量，但回滚脚本还没有完善。在凌晨，worker 消费堆积，"
        "lag 最高到了八万，告警延迟了六分钟。临时扩容已经止血，根因可能是库存。"
    )

    def correct_batch(raw, cfg, **kwargs):
        return corrected_text, {"total_tokens": 42}, False

    monkeypatch.setattr(asr_correct, "correct_transcript", correct_batch)

    class FakeSuggestionClient:
        def post_json(self, url, headers, body, timeout):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "suggestion_text": "建议确认灰度期间的回滚负责人和告警阈值。",
                                    "confidence": 0.92,
                                    "trigger_reason": "灰度发布缺少回滚责任和监控确认",
                                },
                                ensure_ascii=False,
                            ),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18},
            }

    monkeypatch.setattr(llm_service, "HttpxLlmClient", lambda: FakeSuggestionClient())
    client = TestClient(create_app(data_dir=tmp_path))
    _enable_l2(client)
    context, ws = _start_live_session(monkeypatch, client, "semantic_quality_recovery", raw_text)
    stream_ended = False
    try:
        before = client.get("/live/asr/sessions/semantic_quality_recovery/events").json()
        assert before["event_source"]["asr_semantic_quality"]["status"] == "blocked"
        assert "asr_semantic_quality_blocked" in before["event_source"]["acceptance_blockers"]

        correction = client.post(
            "/live/asr/sessions/semantic_quality_recovery/realtime-corrections/run-once",
            json={"force": False},
        )
        assert correction.status_code == 200
        correction_body = correction.json()
        assert correction_body["called"] is True, json.dumps(correction_body, ensure_ascii=False)
        assert correction_body["gate"]["reason"] in {
            "semantic_quality_recovery",
            "min_batch_chars_reached",
        }
        assert correction_body["revision_count"] == 1

        # A later ASR persistence checkpoint must project the accepted revision,
        # rather than reintroducing the raw semantic-quality blocker.
        ws.send_bytes(b"\x00" * 3200)
        # The recognizer repeats the same final/segment identity. Production
        # deliberately does not emit that duplicate as a UI-only final, so END
        # is the bounded stream synchronization point for its persistence
        # checkpoint instead of waiting forever for a final that must not exist.
        ws.send_text("END")
        terminal_events = []
        while True:
            terminal_event = json.loads(ws.receive_text())
            terminal_events.append(terminal_event)
            if terminal_event.get("event_type") == "end_of_stream":
                break
        stream_ended = True
        assert not any(event.get("event_type") == "final" for event in terminal_events)
        recovered = client.get("/live/asr/sessions/semantic_quality_recovery/events").json()
        assert recovered["event_source"]["asr_semantic_quality"]["status"] == "passed"
        assert "asr_semantic_quality_blocked" not in recovered["event_source"]["acceptance_blockers"]

        suggestions = client.post(
            "/live/asr/sessions/semantic_quality_recovery/auto-suggestions/run-once",
        )
        assert suggestions.status_code == 200
        assert suggestions.json()["generated_card_count"] == 1
        assert suggestions.json()["suggestion_cards"]
    finally:
        if not stream_ended:
            ws.send_text("END")
        context.__exit__(None, None, None)
