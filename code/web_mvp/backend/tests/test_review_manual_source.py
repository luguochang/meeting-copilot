"""Durable review regeneration across the HTTP, SQLite and export boundaries.

The only deterministic stand-in here is the remote completion boundary. The
meeting fixture is seeded directly and does not exercise speech recognition.
"""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import secrets
from threading import Event
import time
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.post_meeting_failures import PostMeetingFailure
from meeting_copilot_web_mvp.v2_persistence import JobLeaseLostError, ReviewSourceChangedError

MID = "manual-source"
BASE = f"/v2/meetings/{MID}"
ORIGINAL = "请王明周四提交发布清单，负责人已确认。"
FRIDAY = ORIGINAL.replace("周四", "周五")
USAGE = {"prompt_tokens": 11, "completion_tokens": 12, "total_tokens": 23}


def now():
    return time.time_ns() // 1_000_000


def provider_capture(monkeypatch):
    calls = []

    def minutes(text, *_args, **_kwargs):
        calls.append(("minutes", text))
        structured = {
            "background": text, "decisions": [text], "risks": [], "open_questions": [],
            "action_items": [{"item": text, "owner": "王明", "deadline": text[3:5]}],
        }
        return "# 发布安排\n" + text, structured, USAGE, False

    def approach(text, *_args, **_kwargs):
        calls.append(("approach", text))
        return [{"card_id": "release", "title": "核对清单", "body": text}], USAGE, False

    config = llm_service.LlmConfig(base_url="https://provider.invalid", api_key=secrets.token_hex(), model="test")
    monkeypatch.setattr(llm_service.LlmConfig, "from_env", classmethod(lambda _cls: config))
    monkeypatch.setattr(llm_service, "build_minutes_artifact", minutes)
    monkeypatch.setattr(llm_service, "build_approach_cards", approach)
    return calls


@pytest.fixture
def meeting(tmp_path, monkeypatch):
    calls = provider_capture(monkeypatch)
    app = create_app(data_dir=tmp_path, semantic_projection_mode="llm_first")
    p = app.state.v2_persistence
    p.commit_final_and_enqueue(
        meeting_id=MID, final_id="f1", segment_id="s1", text=ORIGINAL, normalized_text=ORIGINAL,
        started_at_ms=0, ended_at_ms=1_000, evidence_hash="original", now_ms=now(), enqueue_answer=False,
    )
    app.state.asr_live_repository.create({
        "session_id": MID, "source": "live_asr_stream", "trace_kind": "live_event",
        "provider": "sherpa_xasr_960", "provider_mode": "real", "is_mock": False,
        "input_source": "browser_live_mic", "ingest_mode": "live_asr_stream",
        "asr_fallback_used": False, "degradation_reasons": [],
        "events": [{"id": "final:s1", "event_type": "transcript_final", "payload": {
            "segment_id": "s1", "text": ORIGINAL, "normalized_text": ORIGINAL,
        }}],
    })
    p.end_meeting(meeting_id=MID, now_ms=now())
    with p._write_transaction():
        p._conn.execute("UPDATE jobs SET status='cancelled' WHERE meeting_id=? AND kind='correction'", (MID,))
    client = TestClient(app)
    try:
        yield SimpleNamespace(p=p, app=app, client=client, calls=calls)
    finally:
        client.close()
        p.close()


def save(meeting, text):
    doc = meeting.client.get(BASE + "/snapshot").json()["documents"].get("transcript", {})
    body = {"segments": [{"segment_id": "s1", "text": text, "started_at_ms": 0, "ended_at_ms": 1_000}]}
    response = meeting.client.patch(BASE + "/documents/transcript", json={
        "expected_revision": doc.get("revision", 0), "content_json": body,
    })
    assert response.status_code == 200
    return response.json()["document"]


def claim(meeting, kind):
    job = meeting.p.claim_next_job(worker_id="manual", lane=kind, now_ms=now(), lease_ms=90_000)
    assert job
    return job


def finish(meeting, kind):
    job = claim(meeting, kind)
    result = meeting.app.state.v2_post_job_handler_impls[kind](job)
    assert meeting.p.complete_job(job_id=job["id"], worker_id="manual", now_ms=now(), output=result)
    return result


def check_exports(client):
    exported = {fmt: client.get(BASE + "/export", params={"format": fmt}) for fmt in ("markdown", "docx", "json")}
    assert all(response.status_code == 200 for response in exported.values())
    with ZipFile(BytesIO(exported["docx"].content)) as archive:
        xml = archive.read("word/document.xml").decode("utf8")
    for body, heading in ((exported["markdown"].text, "行动项"), (xml, "待办")):
        assert "周五" in body and "周四" not in body
        assert heading in body and "王明" in body
    data = exported["json"].json()
    for key in ("minutes", "action_items", "transcript", "decision_candidates", "approach_cards"):
        body = json.dumps(data[key], ensure_ascii=False)
        assert "周五" in body and "周四" not in body, key
    assert "周四" in data["transcript_versions"][0]["raw_asr"]["text"]
    assert "周五" in data["transcript_versions"][0]["effective"]["text"]


def test_saved_friday_supersedes_thursday_in_minutes_actions_approach_and_three_exports(meeting):
    for kind in ("index", "minutes", "approach"):
        finish(meeting, kind)
    assert meeting.calls == [("minutes", ORIGINAL), ("approach", ORIGINAL)]
    document = save(meeting, FRIDAY)
    for kind, path in (("minutes", "documents/minutes/regenerate"), ("approach", "jobs/approach/retry")):
        response = meeting.client.post(f"{BASE}/{path}", json={})
        assert response.status_code == 200 and response.json()["created"]
        finish(meeting, kind)
    assert meeting.calls[2:] == [("minutes", FRIDAY), ("approach", FRIDAY)]
    snapshot = meeting.client.get(BASE + "/snapshot").json()
    assert snapshot["documents"]["minutes"]["ai_generated"]["source_transcript_revision"] == document["revision"]
    assert FRIDAY in snapshot["minutes"]["markdown"]
    assert snapshot["minutes"]["structured"]["action_items"][0]["deadline"] == "周五"
    actions = snapshot["documents"]["action_items"]["ai_generated"]["content"]["action_items"]
    assert actions[0]["deadline"] == "周五"
    assert snapshot["approach_cards"][0]["body"] == FRIDAY
    check_exports(meeting.client)


@pytest.mark.parametrize("kind", ["minutes", "approach"])
def test_manual_revision_cannot_be_published_from_late_response(meeting, monkeypatch, kind):
    save(meeting, FRIDAY)
    job = claim(meeting, kind)
    entered, release = Event(), Event()
    target = "build_minutes_artifact" if kind == "minutes" else "build_approach_cards"
    generate = getattr(llm_service, target)

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return generate(*args, **kwargs)

    monkeypatch.setattr(llm_service, target, delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(meeting.app.state.v2_post_job_handler_impls[kind], job)
        assert entered.wait(4)
        try:
            save(meeting, FRIDAY.replace("周五", "下周一"))
            # A save back to identical text is a distinct authored revision too.
            save(meeting, FRIDAY)
            retry = meeting.client.post(f"{BASE}/jobs/{kind}/retry", json={})
        finally:
            release.set()
        assert isinstance(future.exception(timeout=4), ReviewSourceChangedError)
    assert retry.json()["created"] and retry.json()["job"]["id"] != job["id"]
    snapshot = meeting.p.get_snapshot(MID)
    assert snapshot["minutes"] is None and snapshot["approach_cards"] == []
    record = meeting.app.state.asr_live_repository.get(MID)
    assert not record.get("minutes") and not record.get("approach_cards")


@pytest.mark.parametrize("kind", ["minutes", "approach"])
def test_rejected_source_is_not_retryable_until_edited(meeting, kind):
    job = claim(meeting, kind)
    assert meeting.p.fail_job(
        job_id=job["id"], worker_id="manual", now_ms=now(), error_class="post_meeting_source_ineligible",
    )
    with pytest.raises(ValueError, match="post_meeting_source_ineligible"):
        meeting.p.enqueue_review_job(meeting_id=MID, kind=kind, now_ms=now())
    save(meeting, FRIDAY)
    assert meeting.p.enqueue_review_job(meeting_id=MID, kind=kind, now_ms=now())["created"]
    finish(meeting, kind)
    assert meeting.calls == [(kind, FRIDAY)]


@pytest.mark.parametrize("suffix,kind", [("minutes","minutes"), ("minutes.json","minutes"), ("approach-cards","approach")])
def test_legacy_regeneration_uses_saved_manual_source(meeting, suffix, kind):
    save(meeting, FRIDAY)
    response = meeting.client.post(f"/live/asr/sessions/{MID}/{suffix}", json={"mode": "enabled"})
    assert response.status_code == 200
    assert meeting.calls == [(kind, FRIDAY)]
    result = meeting.app.state.asr_live_repository.get(MID)
    assert FRIDAY in (result["minutes"]["minutes_md"] if kind == "minutes" else result["approach_cards"][0]["body"])
    assert result["events"][0]["payload"]["text"] == ORIGINAL


def test_edit_during_direct_minutes_request_cannot_overwrite_saved_copy(meeting, monkeypatch):
    generate = llm_service.build_minutes_artifact

    def edit_during_generation(*args, **kwargs):
        save(meeting, FRIDAY)
        return generate(*args, **kwargs)

    monkeypatch.setattr(llm_service, "build_minutes_artifact", edit_during_generation)
    response = meeting.client.post(f"/live/asr/sessions/{MID}/minutes", json={"mode": "enabled"})
    assert response.status_code == 409
    assert not meeting.app.state.asr_live_repository.get(MID).get("minutes")


def test_search_index_tracks_author_without_advancing_authored_revision(meeting):
    save(meeting, FRIDAY)
    source = meeting.p.capture_review_source(MID)
    finish(meeting, "index")
    doc = meeting.p._conn.execute("SELECT transcript_text FROM search_documents WHERE meeting_id=?", (MID,)).fetchone()
    assert doc["transcript_text"] == FRIDAY
    assert meeting.p.capture_review_source(MID) == source


def test_cached_normalization_does_not_override_a_manual_edit(meeting):
    body = {"segments": [{"segment_id": "s1", "text": FRIDAY, "normalized_text": ORIGINAL}]}
    response = meeting.client.patch(BASE + "/documents/transcript", json={"expected_revision": 0, "content_json": body})
    assert response.status_code == 200
    for kind in ("minutes", "approach"):
        finish(meeting, kind)
    check_exports(meeting.client)


def test_blank_saved_transcript_never_reverts_to_raw_asr_or_initiates_provider_call(meeting):
    save(meeting, "")
    job = claim(meeting, "minutes")
    with pytest.raises(PostMeetingFailure, match="post_meeting_source_ineligible"):
        meeting.app.state.v2_post_job_handler_impls["minutes"](job)
    assert not meeting.calls


def test_expired_generation_never_calls_model_or_rebinds_new_source(meeting):
    job = claim(meeting, "minutes")
    assert meeting.p.fail_job(
        job_id=job["id"], worker_id="manual", now_ms=now(), error_class="post_meeting_source_ineligible",
    )
    save(meeting, FRIDAY)
    with pytest.raises(JobLeaseLostError):
        meeting.app.state.v2_post_job_handler_impls["minutes"](job)
    assert not meeting.calls


def test_legacy_last_segment_hash_blocks_same_text_and_allows_new_asr_revision(meeting):
    job = claim(meeting, "minutes")
    with meeting.p._write_transaction():
        meeting.p._conn.execute("UPDATE jobs SET evidence_hash='original' WHERE id=?", (job["id"],))
    assert meeting.p.fail_job(
        job_id=job["id"], worker_id="manual", now_ms=now(), error_class="post_meeting_source_ineligible",
    )
    with pytest.raises(ValueError, match="post_meeting_source_ineligible"):
        meeting.p.enqueue_review_job(meeting_id=MID, kind="minutes", now_ms=now())
    meeting.p.commit_transcript_revision(
        meeting_id=MID, segment_id="s1", expected_evidence_hash="original", corrected_text=FRIDAY,
        revision_id="changed", now_ms=now(), evidence_remap_reason="validated_meaning_preserved_correction",
    )
    assert meeting.p.enqueue_review_job(meeting_id=MID, kind="minutes", now_ms=now())["created"]
    finish(meeting, "minutes")
    assert meeting.calls == [("minutes", FRIDAY)]
