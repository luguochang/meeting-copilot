from __future__ import annotations

import asyncio
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.v2_persistence import IntelligenceDeadlineExceeded, REVIEW_JOB_DEADLINE_MS
from meeting_copilot_web_mvp.v2_pipeline import DurableJobExecutor


@pytest.fixture
def gateway(monkeypatch):
    requests = []
    plan = {"status": 200, "delay": 0}

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["content-length"]))
            requests.append(self.path)
            time.sleep(plan["delay"])
            status = plan["status"]
            body = ({"choices": [{"message": {"content": '{"background":"fixture minutes"}'}}]}
                    if status == 200 else {"error": {"message": "untrusted gateway diagnostic"}})
            self.send_response(status)
            self.end_headers()
            try:
                self.wfile.write(json.dumps(body).encode())
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    monkeypatch.delenv("LLM_GATEWAY_PROXY_URL", raising=False)
    config = llm_service.LlmConfig(base_url=f"http://127.0.0.1:{server.server_port}", api_key="fixture",
                                   model="fixture", timeout_seconds=0.5)
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda _cls: config))
    try:
        yield requests, plan, config
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def meeting(tmp_path, gateway):
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    p = app.state.v2_persistence
    now = time.time_ns() // 1_000_000
    p.commit_final_and_enqueue(meeting_id="review", final_id="f1", segment_id="s1", text="接口已经核对。",
        normalized_text="接口已经核对。", started_at_ms=0, ended_at_ms=1000, evidence_hash="fixture",
        now_ms=now, enqueue_answer=False)
    app.state.asr_live_repository.create({
        "session_id": "review", "source": "live_asr_stream", "trace_kind": "live_event",
        "provider": "funasr_realtime", "provider_mode": "real", "is_mock": False,
        "input_source": "browser_live_mic", "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False, "degradation_reasons": [],
        "minutes": {"minutes_md": "prior draft"}, "approach_cards": [{"card_id": "prior-card"}],
        "events": [{"id": "final:s1", "event_type": "transcript_final", "payload": {
            "segment_id": "s1", "text": "接口已经核对。", "normalized_text": "接口已经核对。",
        }}],
    })
    p.end_meeting(meeting_id="review", now_ms=now)
    p.save_user_final_document(meeting_id="review", document_kind="minutes", expected_revision=0,
                               content={"markdown": "manual draft"}, now_ms=now)
    with p._write_transaction():
        p._conn.execute("UPDATE jobs SET status='cancelled' WHERE kind NOT IN ('minutes','approach','index')")
    try:
        yield app
    finally:
        p.close()


def drive(app, kind):
    p = app.state.v2_persistence
    worker = DurableJobExecutor(p, correction_handler=lambda _j: {}, suggestion_handler=lambda _j: {},
        additional_handlers={kind: app.state.v2_post_job_handler_impls[kind]}, retry_initial_ms=0, retry_max_ms=0)
    async def process():
        for _ in range(3):
            job = p.claim_next_job(worker_id="test", lane=kind, now_ms=time.time_ns() // 1_000_000, lease_ms=60_000)
            if not job:
                break
            await worker._execute_claimed_job(kind, "test", job)
    asyncio.run(process())
    return p.get_snapshot("review")["review_jobs"][kind]


@pytest.mark.parametrize("kind", ["minutes", "approach"])
@pytest.mark.parametrize("status,attempts,code", [
    (401, 1, "post_meeting_provider_auth_invalid"), (429, 3, "provider_429"),
    (503, 3, "post_meeting_provider_unavailable"),
])
def test_real_gateway_status_controls_durable_attempts_and_preserves_original(meeting, gateway, kind, status, attempts, code):
    requests, plan, _ = gateway
    plan["status"] = status
    job = drive(meeting, kind)
    assert (job["status"], job["attempts"], job["error_class"], len(requests)) == ("failed", attempts, code, attempts)
    assert "untrusted" not in json.dumps(job)
    record = meeting.state.asr_live_repository.get("review")
    assert record["minutes"]["minutes_md"] == "prior draft" and record["approach_cards"] == [{"card_id": "prior-card"}]


def test_end_retry_and_refresh_share_one_attempt_and_recover_after_timeout(meeting, gateway):
    p = meeting.state.v2_persistence
    client = TestClient(meeting)
    url = "/v2/meetings/review/jobs/minutes/retry"
    original = p.get_snapshot("review")["review_jobs"]["minutes"]["id"]
    assert client.post(url).json()["job"]["id"] == original
    # Match a persisted ended meeting whose automatic task missed its durable deadline.
    with p._write_transaction():
        p._conn.execute("UPDATE jobs SET deadline_at_ms=1 WHERE kind IN ('minutes','approach','index')")
    assert p.claim_next_job(worker_id="test", lane="minutes", now_ms=time.time_ns() // 1_000_000, lease_ms=1000) is None
    snapshot = client.get("/v2/meetings/review/snapshot").json()
    assert snapshot["review_jobs"]["minutes"]["error_class"] == "deadline_exceeded"
    assert snapshot["review"]["status"] == "failed"
    request = {"expected_job_id": original}
    retry = client.post(url, json=request).json()
    assert retry["created"] and retry["job"]["id"] != original
    assert drive(meeting, "minutes")["status"] == "succeeded"
    again = client.post(url, json=request).json()
    assert again["created"] is False and again["job"]["id"] == retry["job"]["id"]
    refreshed = client.get("/v2/meetings/review/snapshot").json()
    assert "fixture minutes" in refreshed["minutes"]["markdown"]
    assert refreshed["documents"]["minutes"]["user_final"]["content"]["markdown"] == "manual draft"
    assert len(gateway[0]) == 1


def test_delayed_gateway_reports_timeout_without_publishing_and_can_recover(meeting, gateway):
    requests, plan, config = gateway
    config.timeout_seconds = 0.05
    plan["delay"] = 0.15
    job = drive(meeting, "minutes")
    assert (job["status"], job["error_class"], len(requests)) == ("failed", "provider_timeout", 3)
    assert meeting.state.asr_live_repository.get("review")["minutes"]["minutes_md"] == "prior draft"
    plan["delay"] = 0
    config.timeout_seconds = 1
    assert TestClient(meeting).post("/v2/meetings/review/jobs/minutes/retry", json={"expected_job_id": job["id"]}).json()["created"]
    assert drive(meeting, "minutes")["status"] == "succeeded"
    assert len(requests) == 4


def test_offline_wait_does_not_consume_deadline_or_create_another_job(meeting):
    p = meeting.state.v2_persistence
    now = time.time_ns() // 1_000_000
    job = p.claim_next_job(worker_id="offline", lane="minutes", now_ms=now, lease_ms=1000)
    p.defer_job(job_id=job["id"], worker_id="offline", now_ms=now, next_attempt_at_ms=now+1000,
                error_class="ProviderRuntimeNotConfiguredDeferred")
    later = now + REVIEW_JOB_DEADLINE_MS * 5
    p.claim_next_job(worker_id="other-lane", lane="index", now_ms=later, lease_ms=1000)
    assert p.get_job(job["id"])["status"] == "retry_wait"
    resumed = p.claim_next_job(worker_id="connected", lane="minutes", now_ms=later, lease_ms=1000)
    assert resumed["id"] == job["id"] and resumed["attempts"] == 1
    assert resumed["deadline_at_ms"] == later + REVIEW_JOB_DEADLINE_MS


@pytest.mark.parametrize("endpoint", ["minutes", "minutes.json"])
def test_failed_explicit_generation_keeps_previous_draft(meeting, gateway, endpoint):
    requests, plan, _ = gateway
    plan["status"] = 401
    response = TestClient(meeting).post(f"/live/asr/sessions/review/{endpoint}", json={"mode": "enabled"})
    assert response.status_code == 200 and response.json()["degraded"]
    assert len(requests) == 1
    assert meeting.state.asr_live_repository.get("review")["minutes"] == {"minutes_md": "prior draft"}


def test_retry_during_a_legacy_end_attempt_reuses_the_active_job(meeting):
    p = meeting.state.v2_persistence
    # Releases before whole-transcript end-job identity stored only the final segment.
    with p._write_transaction():
        p._conn.execute("UPDATE jobs SET evidence_hash='fixture', input_version=1 WHERE kind='minutes'")
    job = p.claim_next_job(worker_id="legacy", lane="minutes", now_ms=time.time_ns() // 1_000_000, lease_ms=60_000)
    response = TestClient(meeting).post("/v2/meetings/review/documents/minutes/regenerate",
                                        json={"expected_job_id": job["id"]}).json()
    assert not response["created"] and response["job"]["id"] == job["id"]


@pytest.mark.parametrize("kind", ["minutes", "approach"])
def test_expired_claim_does_not_start_another_provider_request(meeting, gateway, kind):
    p = meeting.state.v2_persistence
    now = time.time_ns() // 1_000_000
    # Claim immediately before the deadline, then let the handler enter after it.
    with p._write_transaction():
        p._conn.execute("UPDATE jobs SET deadline_at_ms=?, next_attempt_at_ms=? WHERE kind=?", (now - 1, now - 2, kind))
    job = p.claim_next_job(worker_id="late", lane=kind, now_ms=now - 2, lease_ms=60_000)
    assert job is not None
    with pytest.raises(IntelligenceDeadlineExceeded):
        meeting.state.v2_post_job_handler_impls[kind](job)
    assert not gateway[0]


def test_final_attempt_with_eight_seconds_left_uses_available_transcript(meeting, gateway):
    p = meeting.state.v2_persistence
    now = time.time_ns() // 1_000_000
    # Timing of the ended 29 November meeting, with synthetic text and a loopback model.
    remaining_ms = 8013
    with p._write_transaction():
        p._conn.execute("UPDATE jobs SET status='running' WHERE kind='correction'")
        p._conn.execute("UPDATE jobs SET status='retry_wait', attempts=2, created_at_ms=?, "
                        "next_attempt_at_ms=?, deadline_at_ms=? WHERE kind='minutes'",
                        (now - (REVIEW_JOB_DEADLINE_MS - remaining_ms), now, now + remaining_ms))
    job = drive(meeting, "minutes")
    assert (job["status"], job["attempts"], len(gateway[0])) == ("succeeded", 3, 1)
    assert job["output"]["correction_degraded"] is True
    assert p.get_snapshot("review")["minutes"]["markdown"].startswith("# 会议纪要")
