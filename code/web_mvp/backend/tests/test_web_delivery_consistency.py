"""Real FastAPI & SQLite contracts for ambiguous outcomes in a local workbench."""
import hashlib
from io import BytesIO
import secrets
import wave

from fastapi.testclient import TestClient
import pytest

from meeting_copilot_web_mvp.app import create_app


@pytest.fixture
def web(tmp_path):
    app = create_app(data_dir=tmp_path)
    try:
        yield TestClient(app)
    finally:
        app.state.v2_persistence.close()


def wav(value=0):
    buf = BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", ""))
        writer.writeframes(value.to_bytes(2, "little") * 16000)
    return buf.getvalue()


def test_replayed_create_returns_single_meeting(web):
    def create(title):
        return web.post("/v2/meetings", headers={"Idempotency-Key": "single"},
                        json={"title": title, "meeting_id": "single"})
    first = create("验收")
    assert first.status_code == 201
    assert first.json() == create("验收").json()
    assert create("changed").status_code == 409


def upload(web, value=0):
    return web.post("/v2/meetings/import-audio", files={"file": ("silent.wav", wav(value), "audio/wav")},
                    data={"defer_transcription": "true"}, headers={"Idempotency-Key": "replay-one"})


def test_import_rollback_leaves_no_duplicate_on_database_error(web, tmp_path, monkeypatch):
    import sqlite3
    store = web.app.state.v2_persistence
    original = store._insert_import_job_locked

    def fail(**kwargs):
        raise sqlite3.OperationalError("simulated transaction failure")

    monkeypatch.setattr(store, "_insert_import_job_locked", fail)
    assert upload(web).status_code == 503
    assert not store.list_meetings()
    assert not any(p.is_file() for p in (tmp_path / "audio_assets").rglob("*"))
    monkeypatch.setattr(store, "_insert_import_job_locked", original)
    assert upload(web).status_code == 202
    assert len(store.list_meetings()) == 1


def test_concurrent_replay_accepts_one_upload(web):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=3) as pool:
        responses = list(pool.map(upload, [web] * 3))
    assert [r.status_code for r in responses] == [202] * 3
    assert len({r.json()["meeting_id"] for r in responses}) == 1
    assert len(web.app.state.v2_persistence.list_import_jobs()) == 1


def test_import_replay_across_restart_and_file_mismatch(tmp_path):
    first = create_app(data_dir=tmp_path)
    response = upload(TestClient(first))
    first.state.v2_persistence.close()
    assert response.status_code == 202
    app = create_app(data_dir=tmp_path)
    try:
        client = TestClient(app)
        repeat = upload(client)
        assert repeat.status_code == 202
        assert repeat.json()["meeting_id"] == response.json()["meeting_id"]
        assert repeat.json()["import_job"]["id"] == response.json()["import_job"]["id"]
        assert upload(client, 9).status_code == 409
        assert len(app.state.v2_persistence.list_import_jobs()) == 1
        assert (tmp_path / response.json()["source_audio"]["relative_path"]).read_bytes() == wav()
    finally:
        app.state.v2_persistence.close()


@pytest.mark.parametrize("text", ["", "已核对，周五交付"])
def test_review_status_prefers_final_over_original(text):
    from meeting_copilot_web_mvp.services.formal_snapshot import FormalSnapshotMixin
    final = {"modified": True, "content": {"segments": [{"text": text}]}}
    snapshot = {"audio": {"status": "saved"}, "segments": [{"text": "周四"}],
                "documents": {"transcript": {"user_final": final}}}
    result = FormalSnapshotMixin._recording_review_state(snapshot)
    assert ("review_status" in result) == (not text)


def test_no_speech_saved_is_not_waiting_for_jobs(web, tmp_path):
    persistence = web.app.state.v2_persistence
    persistence.create_meeting(meeting_id="silent", title="静音", now_ms=1000)
    (tmp_path / "silent.wav").write_bytes(wav())
    persistence.register_imported_recording(
        meeting_id="silent", source_type="imported_original", relative_path="silent.wav",
        sha256=hashlib.sha256(wav()).hexdigest(), sample_rate_hz=16000, sample_count=16000,
        duration_ms=1000, file_size_bytes=len(wav()), started_at_ms=1000, now_ms=2000,
    )
    persistence.end_meeting(meeting_id="silent", now_ms=2100)
    result = web.get("/v2/meetings/silent/snapshot").json()
    assert result["audio"]["status"] == "saved"
    assert result["review_status"]["message"] == "已保存录音，未识别到有效发言"
    assert not result["review_status"]["retryable"]
    with persistence._write_transaction():
        persistence._conn.execute("UPDATE jobs SET status='running' WHERE meeting_id='silent'")
    assert not web.get("/v2/meetings?status=processing").json()["meetings"]
    assert web.get("/v2/meetings?status=ready").json()["meetings"][0]["audio_status"] == "saved"


@pytest.mark.parametrize("url", ["jobs/minutes/retry", "documents/minutes/regenerate"])
def test_ineligible_review_is_actionable_and_does_not_requeue(web, url):
    store = web.app.state.v2_persistence
    store.create_meeting(meeting_id="short", title="短句", now_ms=1000)
    web.app.state.commit_v2_final("short", {
        "event_type": "final", "segment_id": "one", "text": "很短一段", "normalized_text": "很短一段",
        "start_ms": 100, "end_ms": 900,
    })
    job = store.enqueue_review_job(meeting_id="short", kind="minutes", now_ms=2000)["job"]
    with store._write_transaction():
        store._conn.execute("UPDATE jobs SET status='failed', error_class='post_meeting_source_ineligible' WHERE id=?",
                            (job["id"],))
    base = "/v2/meetings/short"
    before = web.get(base + "/snapshot").json()["review_jobs"]["minutes"]
    assert before["error_class"] == "post_meeting_source_ineligible"
    assert before["retryable"] is False
    response = web.post(base + "/" + url, json={})
    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "post_meeting_source_ineligible"
    assert web.get(base + "/snapshot").json()["review_jobs"]["minutes"]["id"] == job["id"]


def test_delete_web_credentials_exposes_only_effective_environment_metadata(web, monkeypatch):
    value = secrets.token_hex(22)
    monkeypatch.setenv("LLM_GATEWAY_BASE_URL", "https://env.example.test")
    monkeypatch.setenv("LLM_GATEWAY_API_KEY", value)
    monkeypatch.setenv("LLM_GATEWAY_MODEL", "environment-model")
    saved = web.put("/providers/config", json={"base_url": "https://web.example.test",
                    "api_key": secrets.token_hex(21), "model": "web-model"})
    assert saved.status_code == 200
    assert saved.json()["config_source"] == "web"
    cleared = web.delete("/providers/config")
    assert cleared.status_code == 200
    assert value not in cleared.text
    assert cleared.json()["configured"] and cleared.json()["config_source"] == "environment"
    assert cleared.json()["model"] == "environment-model"
    assert web.get("/providers/config").json()["config_source"] == "environment"
