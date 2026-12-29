from fastapi.testclient import TestClient

from meeting_copilot_web_mvp.app import create_app


def test_independent_note_autosave_page_archive_and_conflict(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        created = client.post("/v2/notes", json={})
        assert created.status_code == 201
        note = created.json()["note"]
        assert note["standalone"] and note["meeting_id"] is None and note["source_kind"] == "manual"
        assert note["title"] == "未命名笔记" and note["body"] == ""
        path = f"/v2/notes/{note['note_id']}"
        title = client.patch(path, json={"title": "星期五", "expected_version": 1})
        assert title.json()["note"]["title"] == "星期五"
        body = client.patch(path, json={"body": "风险检查", "expected_version": 2})
        assert body.json()["note"]["body"] == "风险检查"
        assert client.patch(path, json={"body": "过期内容", "expected_version": 2}).status_code == 409
        assert client.get(path).json()["note"] == body.json()["note"]
        page = client.get("/v2/notes/page").json()
        assert page["items"] == [body.json()["note"]]
        assert client.patch(path, json={"status": "archived", "expected_version": 3}).status_code == 200
        assert not client.get("/v2/notes").json()["notes"]
        assert client.get("/v2/notes", params={"status": "archived"}).json()["notes"][0]["standalone"]
        assert client.delete(path, params={"expected_version": 4}).status_code == 200


def test_independent_and_deleted_meeting_notes_are_distinct_after_restart(tmp_path):
    app = create_app(data_dir=tmp_path)
    with TestClient(app) as client:
        repo = app.state.v2_persistence
        repo.create_meeting(meeting_id="r4", title="测试会议", now_ms=100)
        source = client.post("/v2/meetings/r4/notes", json={"title": "旧笔记", "body": "会议原文"})
        assert source.status_code == 201 and source.json()["note"]["meeting_id"] == "r4"
        assert client.post("/v2/meetings/r4/notes", json={"body": ""}).status_code == 422
        standalone = client.post("/v2/notes", json={"title": "随记", "body": "独立记录", "meeting_id": None})
        assert standalone.status_code == 201
        filtered = client.get("/v2/notes", params={"meeting_id": "r4"}).json()["notes"]
        assert filtered == [source.json()["note"]]
        with repo._write_transaction():
            repo._conn.execute("DELETE FROM meetings WHERE id = ?", ("r4",))
    with TestClient(create_app(data_dir=tmp_path)) as client:
        notes = {n["title"]: n for n in client.get("/v2/notes").json()["notes"]}
        assert notes["旧笔记"]["meeting_id"] is None and not notes["旧笔记"].get("standalone")
        assert notes["随记"]["meeting_id"] is None and notes["随记"]["standalone"]


def test_standalone_note_rejects_foreign_sources_and_oversized_input(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        for invalid in ({"meeting_id": "another"}, {"source_kind": "ask_ai"}, {"source_message_id": "message"},
                        {"evidence": [{"segment_id": "x", "quote": "原文"}]}, {"title": "字" * 201}):
            assert client.post("/v2/notes", json={"body": "独立", **invalid}).status_code == 422
        assert not client.get("/v2/notes").json()["notes"]


def test_saved_standalone_note_can_be_used_as_active_project_material(tmp_path):
    with TestClient(create_app(data_dir=tmp_path)) as client:
        project = client.post("/v2/knowledge/projects", json={"name": "发布计划"}).json()["project"]
        note = client.post("/v2/notes", json={"title": "发布说明"}).json()["note"]
        update = {"expected_version": note["version"], "body": "风险项必须在周五前确认。"}
        saved = client.patch(f"/v2/notes/{note['note_id']}", json=update).json()["note"]
        path = f"/v2/knowledge/notes/{note['note_id']}/import"
        data = {"project_id": project["id"], "expected_source_version": saved["version"], "auto_confirm": True}
        assert client.post(path, json={**data, "expected_source_version": 1}).status_code == 409
        response = client.post(path, json=data)
        assert response.status_code == 201
        document = response.json()["document"]
        assert document["status"] == "active"
        assert response.json()["version"]["content"] == saved["body"]
        search = client.post("/v2/knowledge/search", json={"project_id": project["id"], "query": "风险项"})
        assert search.status_code == 200 and search.json()["items"]
        assert client.post(path, json=data).json()["already_imported"] is True
