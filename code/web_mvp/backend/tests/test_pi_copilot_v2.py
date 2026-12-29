"""Isolated Pi v2 routing, canonical transcript input, outbox and UI contracts."""

from __future__ import annotations

import asyncio
import json
import time
from threading import Event
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.knowledge_context import retrieve_meeting_knowledge
from meeting_copilot_web_mvp.pi_coach_runtime import PiCoachRuntimeError
from meeting_copilot_web_mvp.repositories.pi_copilot_events import CopilotEvents, EVENT_TYPE
from meeting_copilot_web_mvp.services import pi_copilot_v2 as copilot

ROUTE = "/v2/meetings/team"
SPEECH = "周三灰度先给多少用户，谁负责检查备份，如果持续录音失败应该怎么处理？"
METRICS = {
    "tool_names": ["lookup_project_knowledge", "deliver_card"], "tool_calls": 2,
    "usage": {"prompt_tokens": 980, "completion_tokens": 48, "total_tokens": 1028},
}


class Runtime:
    def __init__(self):
        self.requests = []
        self.closed = False
        self.wait_auto = False
        self.response = {
            "action": "intervention", "metrics": METRICS,
            "intervention": {
                "kind": "knowledge_hit", "headline": "发布规则", "body": "先开放 5%，录音持续失败就停止。",
                "evidence_segment_ids": ["s1"], "source_evidence": [],
            },
        }

    async def evaluate(self, payload):
        self.requests.append(payload)
        if isinstance(self.response, Exception):
            raise self.response
        if self.response.get("metrics") == METRICS:
            await asyncio.to_thread(payload["_on_knowledge_lookup"])
        while self.wait_auto and not payload["context"]["user_request"]:
            await asyncio.sleep(0.01)
        return self.response

    def close(self):
        self.closed = True


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv("MEETING_COPILOT_COACH_RUNTIME", "pi_legacy")
    monkeypatch.setenv("MEETING_COPILOT_SHOW_EXPERIMENTAL_PI", "1")
    monkeypatch.delenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", raising=False)
    monkeypatch.delenv("MEETING_COPILOT_COACH_PROFILE", raising=False)
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "pi")
    monkeypatch.setenv("MEETING_COPILOT_PI_BRIDGE_PREWARM", "0")
    config = llm_service.LlmConfig(
        base_url="https://provider.invalid/v1", api_key="fixture-only",
        model="general", realtime_model="deepseek-flash",
    )
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda cls: config))
    app = create_app(data_dir=tmp_path, prewarm_funasr=False, semantic_projection_mode="llm_first")
    runtime = app.state.pi_coach_runtime = Runtime()
    app.state.v2_persistence.create_meeting(meeting_id="team", title=None, now_ms=1000)

    async def hold_jobs():
        pass

    # Leave correction pending indefinitely. Neither manual nor automatic Pi
    # may wait for it, and no background provider work can leave this fixture.
    monkeypatch.setattr(app.state.v2_executor, "start", hold_jobs)
    with TestClient(app) as client:
        assert client.patch("/settings/pi-coach", json={"enabled": True}).json()["enabled"]
        yield client, app.state, runtime
    assert runtime.closed


def final(state, index, text=SPEECH):
    return state.commit_v2_final("team", {
        "segment_id": f"s{index}", "text": text, "source_track": "system_audio",
        "start_ms": 1000 * index, "end_ms": 1000 * index + 930, "use_source_segment_namespace": False,
    })


def wait_for(state, status, *, job_id=None, count=1):
    until = time.monotonic() + 4
    while time.monotonic() < until:
        history = [e["payload"] for e in state.v2_persistence.list_events("team") if e["type"] == EVENT_TYPE]
        hits = [e for e in history if e["status"] == status and (not job_id or e["job_id"] == job_id)]
        if len(hits) >= count:
            return hits[-1]
        time.sleep(0.01)
    pytest.fail(f"missing {status}, saw {[event['status'] for event in history]}")


def wait_for_provider(runtime):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        if runtime.requests:
            return runtime.requests[0]["request_id"]
        time.sleep(0.01)
    pytest.fail("legacy runtime did not receive the request")


def test_threshold_requires_meaningful_speech_and_retains_new_audio_during_cooldown():
    one = [{"text": "啊" * 24 + "。 ", "transcript_seq": 1}]
    punct = {"text": "……！", "transcript_seq": 2}
    more = {"text": "嗯", "transcript_seq": 3}
    assert copilot.automatic_delay_ms(one + [punct], 0, 0, 900) is None
    assert copilot.automatic_delay_ms([{**more, "text": "行" * 25}], 0, 0, 900) == 0
    assert copilot.automatic_delay_ms([{**more, "transcript_seq": 2}, more], 0, 0, 900) is None
    for text in ("谁来检查？", "熔断", "WASAPI"):
        assert copilot.automatic_delay_ms([{**more, "text": text}], 0, 0, 900) == 0
    assert copilot.automatic_delay_ms(one + [more], 1000, 0, 15_999) == 1
    assert copilot.automatic_delay_ms(one + [more], 1000, 0, 16_000) == 0
    assert copilot.automatic_delay_ms(one + [more], 1000, 1, 16_000) is None


def test_real_final_path_keeps_correction_pending_and_publishes_clickable_evidence(live):
    client, state, runtime = live
    library = state.knowledge_repository
    project = library.create_project("新版本发布")["id"]
    library.bind_meeting_context("team", project)
    doc = library.create_document(project, "发布安排")
    version = library.add_version(doc["id"], "灰度先开放 5%，录音持续失败就停止。", origin="user", expected_revision=doc["revision"])
    library.confirm_version(doc["id"], version["id"], expected_revision=library.get_document(doc["id"])["revision"])
    runtime.response["intervention"]["source_evidence"] = retrieve_meeting_knowledge(library, "team", "灰度")
    assert set(final(state, 1)["job_ids"]) == {"correction"}
    card = wait_for(state, "delivered")
    assert card["tool_calls"] == 2 and card["tokens"] == 1028 and card["latency_ms"] >= 0
    assert card["tool_names"] == METRICS["tool_names"]
    assert card["card"]["grounding_mode"] == "grounded"
    citation, transcript = card["card"]["evidence"]
    assert citation["document_id"] == doc["id"]
    assert transcript["quote"] == SPEECH and transcript["segment_id"] == "s1"
    assert transcript["start_ms"] == 1000 and transcript["end_ms"] == 1930
    assert state.v2_persistence.list_jobs(meeting_id="team")[0]["status"] == "pending"
    payload, = runtime.requests
    assert payload["provider"]["model"] == "deepseek-flash"
    assert payload["provider"]["timeout_ms"] == 12_000
    assert payload["context"]["coach_profile"] == "copilot_v2"
    assert payload["context"]["new_paragraphs"] == [{"id": "s1", "text": SPEECH}]
    assert payload["context"]["priority_mode"] == "realtime"
    snapshot = client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]
    assert snapshot == {"enabled": True, "automatic": True, "latest": card, "cards": [card["card"]]}
    events = client.get(f"{ROUTE}/events").json()["events"]
    assert [e["payload"]["status"] for e in events if e["type"] == EVENT_TYPE] == ["delivered"]
    stream = client.get(f"{ROUTE}/events?once=true", headers={"Accept": "text/event-stream"})
    assert stream.text.count("event: copilot_v2.status") == 1
    assert "fixture-only" not in stream.text
    library.bind_meeting_context("team", library.create_project("其他项目")["id"])
    updated = client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]["cards"][0]
    assert updated["grounding_mode"] == "reference" and updated["evidence"] == [transcript]
    assert updated["body"] == card["card"]["body"]
    assert doc["id"] not in client.get(f"{ROUTE}/events").text


def test_two_short_finals_qualify_once_and_later_speech_fires_without_another_final(live, monkeypatch):
    _, state, runtime = live
    monkeypatch.setattr(copilot, "COOLDOWN_MS", 500)
    final(state, 1, "周三上线。")
    assert not final(state, 1, "周三上线。")["created"]
    final(state, 2, "谁来检查？")
    wait_for(state, "delivered")
    final(state, 3, "张明检查。")
    final(state, 4, "周二十五点前吗？")
    wait_for(state, "delivered", count=2)
    assert len(runtime.requests) == 2
    context = runtime.requests[-1]["context"]
    assert [r["id"] for r in context["context_paragraphs"]] == ["s1", "s2"]
    assert [r["id"] for r in context["new_paragraphs"]] == ["s3", "s4"]


def test_automatic_silence_and_reference_card_are_distinct(live):
    client, state, runtime = live
    runtime.response = {"action": "silent", "decision_reason": "日常寒暄", "metrics": {"tool_calls": 1}}
    final(state, 1)
    assert wait_for(state, "quiet")["quiet_reason"] == "日常寒暄"
    runtime.response = {"action": "intervention", "intervention": {
        "kind": "suggested_reply", "headline": "确认分工", "body": "能再确认备份由谁检查吗？",
        "evidence_segment_ids": ["unknown"], "grounding_mode": "grounded",
    }}
    result = client.post(f"{ROUTE}/coach/request", json={"request": "我可以问什么"})
    assert result.status_code == 202
    card = wait_for(state, "delivered", job_id=result.json()["job"]["id"])["card"]
    assert card["grounding_mode"] == "reference" and not card["evidence"]


def test_manual_shortcuts_do_not_wait_for_an_automatic_run_or_consume_its_cursor(live):
    client, state, runtime = live
    runtime.wait_auto = True
    final(state, 1)
    wait_for_provider(runtime)
    before = CopilotEvents(state.v2_persistence).automatic_cursor("team")
    for index, label in enumerate(sorted(copilot.SHORTCUTS)):
        headers = {"Idempotency-Key": f"test-{index}"}
        response = client.post(f"{ROUTE}/coach/request", json={"request": label}, headers=headers)
        assert response.status_code == 202
        replay = client.post(f"{ROUTE}/coach/request", json={"request": label}, headers=headers)
        assert replay.json() == response.json()
        delivery = wait_for(state, "delivered", job_id=response.json()["job"]["id"])
        assert delivery["user_request"] == label
        assert runtime.requests[-1]["context"]["priority_mode"] == "deep"
    assert len(runtime.requests) == 5
    assert CopilotEvents(state.v2_persistence).automatic_cursor("team") == before
    runtime.wait_auto = False
    wait_for(state, "delivered", count=5)
    assert len(client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]["cards"]) == 5


def test_unavailable_provider_and_errors_are_visible_but_internal_detail_stays_private(live, monkeypatch):
    client, state, runtime = live
    runtime.response = PiCoachRuntimeError("private detail", code="pi_timeout", metrics=METRICS)
    final(state, 1)
    error = wait_for(state, "error")
    assert error["error_code"] == "pi_timeout" and error["tokens"] == 1028
    assert "private detail" not in str(error)
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda cls: None))
    latest = client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]
    assert latest["latest"] == error and not latest["automatic"]


def test_default_visibility_and_explicit_comparison_profiles(live, monkeypatch):
    client, state, _ = live
    monkeypatch.delenv("MEETING_COPILOT_SHOW_EXPERIMENTAL_PI")
    assert client.get("/providers/config").json()["experimental_pi_visible"]
    assert client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]["enabled"]
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", "1")
    assert client.get("/providers/config").json()["experimental_pi_visible"]
    assert client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]["enabled"]
    for profile in ["participation", "legacy"]:
        monkeypatch.setenv("MEETING_COPILOT_COACH_PROFILE", profile)
        snapshot = client.get(f"{ROUTE}/snapshot").json()
        assert snapshot["live_analysis_profile"] == profile and "copilot_v2" not in snapshot
    monkeypatch.setenv("MEETING_COPILOT_COACH_PROFILE", "copilot_v2")
    client.patch("/settings/pi-coach", json={"enabled": False}).raise_for_status()
    assert "copilot_v2" not in client.get(f"{ROUTE}/snapshot").json()
    assert client.post(f"{ROUTE}/coach/request", json={"request": "帮我组织回应"}).status_code == 409
    assert "intelligence" in final(state, 1)["job_ids"]


def test_late_result_cannot_resurrect_deleted_derived_data(live):
    _, state, runtime = live
    runtime.wait_auto = True
    final(state, 1)
    initial = {"job_id": wait_for_provider(runtime), "trigger_type": "transcript_delta"}
    db = state.v2_persistence
    events = CopilotEvents(db)
    token = events._claims["team"][initial["job_id"]]
    with db._write_transaction():
        db._purge_derived_data_locked("team")
    assert not events.publish("team", {**initial, "status": "delivered"}, token)
    runtime.wait_auto = False
    assert not events._claims
    assert events.history("team", 1_000)["latest"] is None


def test_pausing_automatic_advice_keeps_shortcuts_available(live):
    client, state, runtime = live
    client.put(f"{ROUTE}/preparation", json={"proactive_suggestion_policy": "off"}).raise_for_status()
    assert not client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]["automatic"]
    final(state, 1)
    final(state, 2, "我会跟客服确认时间。")
    result = client.post(f"{ROUTE}/coach/request", json={"request": "我刚错过了什么"})
    wait_for(state, "delivered", job_id=result.json()["job"]["id"])
    assert [call["context"]["trigger_type"] for call in runtime.requests] == ["user_request"]
    context = runtime.requests[0]["context"]
    assert [row["id"] for row in context["new_paragraphs"]] == ["s2"]
    assert [row["id"] for row in context["context_paragraphs"]] == ["s1"]


def test_meeting_end_blocks_late_cards_and_future_manual_jobs(live):
    client, state, runtime = live
    runtime.wait_auto = True
    final(state, 1)
    initial = {"job_id": wait_for_provider(runtime), "trigger_type": "transcript_delta"}
    events = CopilotEvents(state.v2_persistence)
    token = events._claims["team"][initial["job_id"]]
    state.v2_persistence.end_meeting(meeting_id="team", now_ms=time.time_ns() // 1_000_000)
    assert not events.publish("team", {**initial, "status": "delivered"}, token)
    assert "copilot_v2" not in client.get(f"{ROUTE}/snapshot").json()
    assert client.post(f"{ROUTE}/coach/request", json={"request": "帮我组织回应"}).status_code == 409
    runtime.wait_auto = False


def test_capture_interruption_retains_cards_and_allows_explicit_help_only(live):
    client, state, runtime = live
    final(state, 1)
    first = wait_for(state, "delivered")
    db = state.v2_persistence
    assert db.recover_interrupted_recordings(now_ms=2_000) == ["team"]
    snapshot = client.get(f"{ROUTE}/snapshot").json()
    assert snapshot["runtime"]["phase"] == "interrupted"
    assert snapshot["copilot_v2"]["cards"] == [first["card"]]
    events = CopilotEvents(db)
    assert not events.publish("team", {**first, "job_id": "stale-auto", "status": "listening"})
    response = client.post(f"{ROUTE}/coach/request", json={"request": "我可以问什么"})
    assert response.status_code == 202
    manual = wait_for(state, "delivered", job_id=response.json()["job"]["id"])
    assert manual["trigger_type"] == "user_request"
    assert len(runtime.requests) == 2


class ProviderStream(httpx.AsyncByteStream):
    def __init__(self):
        self.wait = False
        self.calls = 0

    async def __aiter__(self):
        self.calls += 1
        for part in ["@@CARD kind=deep_answer headline=灰度发布 refs=T1\n", "**结论**", "\n- 小流量验证。"]:
            chunk = {"choices": [{"index": 0, "delta": {"content": part}}]}
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            if part.startswith("**"):
                while self.wait:
                    await asyncio.sleep(0.01)
        yield b'data: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":5,"total_tokens":12}}\n\n'
        yield b"data: [DONE]\n\n"


@pytest.fixture
def python_live(tmp_path, monkeypatch):
    for key in ("COACH_RUNTIME", "REALTIME_COACH_ENABLED", "SHOW_EXPERIMENTAL_PI", "COACH_PROFILE"):
        monkeypatch.delenv("MEETING_COPILOT_" + key, raising=False)
    config = llm_service.LlmConfig(
        base_url="https://api.deepseek.com", api_key=uuid4().hex, model="deepseek-flash",
        api_style="chat_completions",
    )
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda cls: config))
    app = create_app(data_dir=tmp_path, prewarm_funasr=False, semantic_projection_mode="llm_first")
    state = app.state
    state.v2_persistence.create_meeting(meeting_id="team", title=None, now_ms=1000)
    provider = ProviderStream()
    deltas = []

    def serve(_):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=provider)

    async def hold_jobs():
        pass

    def watch(_host, meeting_id, payload):
        assert meeting_id == "team"
        deltas.append(payload)

    monkeypatch.setattr(copilot, "publish_delta", watch)
    monkeypatch.setattr(state.v2_executor, "start", hold_jobs)
    state.realtime_llm_client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    state.pi_coach_runtime = runtime = Runtime()
    with TestClient(app) as client:
        yield client, state, provider, deltas
    assert not runtime.requests


def test_streamed_manual_idempotency_auto_toggle_and_ended_snapshot_without_node(python_live):
    client, state, provider, deltas = python_live
    prep = {"notice_acknowledged": True, "input_device_id": "mic", "correction_mode": "llm_only"}
    client.put(f"{ROUTE}/preparation", json=prep).raise_for_status()
    automatic = f"{ROUTE}/coach/automatic"
    response = client.patch(automatic, json={"automatic": False})
    assert response.json() == {"meeting_id": "team", "automatic": False}
    final(state, 1, "什么是灰度？")
    assert not client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]["automatic"]
    question = "请解释一下刚才提到的发布风险"
    provider.wait = True
    request = {"json": {"request": question}, "headers": {"Idempotency-Key": "same-job"}}
    route = f"{ROUTE}/coach/requests"
    first = client.post(route, **request)
    assert first.status_code == 202
    deadline = time.monotonic() + 3
    while not deltas and time.monotonic() < deadline:
        time.sleep(0.01)
    assert deltas and deltas[0]["delta"] == "**结论**"
    assert deltas[0]["job_id"] == first.json()["job"]["id"]
    assert deltas[0]["time_range_ms"] == {"start_ms": 1000, "end_ms": 1930}
    assert deltas[0]["user_request"] == question
    assert not any(e["type"].startswith("copilot_v2.") for e in state.v2_persistence.list_events("team"))
    assert client.post(route, **request).json() == first.json()
    provider.wait = False
    outcome = wait_for(state, "delivered")
    assert outcome["tokens"] == 12 and outcome["tool_calls"] == 0
    assert outcome["card"]["body"] == "".join(row["delta"] for row in deltas)
    assert client.post(route, **request).json() == first.json()
    assert client.patch(automatic, json={"automatic": True}).json()["automatic"]
    saved = client.get(f"{ROUTE}/preparation").json()
    assert all(saved[key] == value for key, value in prep.items())
    final(state, 2, "如何实现回滚？")
    wait_for(state, "delivered", count=2)
    assert provider.calls == 2
    before = client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]
    assert before["automatic"] and len(before["cards"]) == 2
    assert [c["user_request"] for c in before["cards"]] == [None, question]
    state.v2_persistence.end_meeting(meeting_id="team", now_ms=time.time_ns() // 1_000_000)
    after = client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]
    assert after["cards"] == before["cards"] and not after["automatic"]
    assert client.post(route, **request).status_code == 409
    assert client.patch(automatic, json={"automatic": False}).status_code == 409


def test_copilot_request_validation_and_shortcuts(python_live):
    client, state, provider, _ = python_live
    route = f"{ROUTE}/coach/requests"
    for value in ["   ", None, [], 1, "问" * 501]:
        assert client.post(route, json={"user_request": value}).status_code == 422
    assert client.patch(f"{ROUTE}/coach/automatic", json={"automatic": "false"}).status_code == 422
    assert provider.calls == 0
    for index, (text, kind) in enumerate([*copilot.SHORTCUTS.items(), ("问" * 500, "deep_answer")]):
        response = client.post(route, json={"user_request": text})
        assert response.status_code == 202
        card = wait_for(state, "delivered", job_id=response.json()["job"]["id"])["card"]
        assert card["kind"] == kind and card["user_request"] == text
        assert card["time_range_ms"] == {"start_ms": None, "end_ms": None}
        assert provider.calls == index + 1


def test_all_legacy_cards_survive_history_limits_and_disabled_provider(python_live, monkeypatch):
    client, state, _, _ = python_live
    db = state.v2_persistence
    with db._write_transaction():
        for index in range(190):
            job_id = f"legacy-{index}"
            payload = {"status": "quiet", "job_id": job_id}
            if index < 65:
                payload.update(status="delivered", card={"kind": "suggested_reply", "body": str(index)})
            db._append_event_locked(
                meeting_id="team", event_type=EVENT_TYPE, aggregate_type="meeting_intelligence",
                aggregate_id=job_id, idempotency_key=job_id, occurred_at_ms=index, payload=payload,
            )
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda cls: None))
    db.end_meeting(meeting_id="team", now_ms=time.time_ns() // 1_000_000)
    snapshot = client.get(f"{ROUTE}/snapshot").json()["copilot_v2"]
    assert not snapshot["enabled"] and not snapshot["automatic"]
    assert [c["body"] for c in snapshot["cards"]] == list(map(str, reversed(range(65))))
    assert all(c["time_range_ms"] is None and c["user_request"] is None for c in snapshot["cards"])


def queue_two_questions(python_live):
    client, state, provider, deltas = python_live
    route = f"{ROUTE}/coach/requests"
    provider.wait = True
    client.post(route, json={"request": "第一问"}).raise_for_status()
    deadline = time.monotonic() + 3
    while not deltas and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(deltas) == 1
    queued = client.post(route, json={"request": "第二问"}).raise_for_status()
    events = CopilotEvents(state.v2_persistence)
    while len(events._claims.get("team", {})) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(events._claims["team"]) == 2
    return events, queued.json()["job"]["id"]


def test_queued_question_reports_disabled_provider(python_live):
    client, state, provider, _ = python_live
    _, job_id = queue_two_questions(python_live)
    client.patch("/settings/pi-coach", json={"enabled": False}).raise_for_status()
    provider.wait = False
    error = wait_for(state, "error")
    assert error["job_id"] == job_id and error["error_code"] == "pi_unavailable" and provider.calls == 1


def test_end_revokes_live_deltas_and_cancels_a_queued_provider_call(python_live, monkeypatch):
    _, state, provider, deltas = python_live
    events, _ = queue_two_questions(python_live)
    finished = Event()
    jobs = set(events._claims["team"])
    release = CopilotEvents.release

    def observe_release(self, meeting_id, job_id, token):
        release(self, meeting_id, job_id, token)
        jobs.discard(job_id)
        if not jobs:
            finished.set()

    monkeypatch.setattr(CopilotEvents, "release", observe_release)
    state.v2_persistence.end_meeting(meeting_id="team", now_ms=time.time_ns() // 1_000_000)
    assert not events._claims
    provider.wait = False
    assert finished.wait(3)
    assert provider.calls == 1 and len(deltas) == 1
    assert not any(e["type"] == EVENT_TYPE for e in state.v2_persistence.list_events("team"))


def test_disabled_setting_blocks_direct_runtime_and_both_request_routes(python_live, monkeypatch):
    client, _, provider, _ = python_live
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "direct")
    client.patch("/settings/pi-coach", json={"enabled": False}).raise_for_status()
    for endpoint in ("requests", "request"):
        result = client.post(f"{ROUTE}/coach/{endpoint}", json={"request": "我可以问什么"})
        assert result.status_code == 409 and result.json()["detail"]["error"] == "pi_coach_disabled"
    assert not provider.calls
