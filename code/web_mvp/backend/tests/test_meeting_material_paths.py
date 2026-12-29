"""Exercise real filesystem publication, isolated extraction and cleanup on deep roots."""
import os
import time
from pathlib import PureWindowsPath

import pytest

from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository
from meeting_copilot_web_mvp.meeting_material_jobs import MeetingMaterialJobQueue, MeetingMaterialJobRunner
from meeting_copilot_web_mvp.meeting_materials import MeetingMaterialImportService, MeetingMaterialsRepository
from meeting_copilot_web_mvp.repositories.attachment_paths import _windows_material_root


def test_deep_data_root_keeps_relative_owner_paths_and_allows_cleanup(tmp_path):
    root = tmp_path
    while len(str(root)) < 176:
        root /= "测试目录 with spaces"
    library = KnowledgeRepository(tmp_path / "material.db")
    try:
        repo = MeetingMaterialsRepository(library)
        importer = MeetingMaterialImportService(repo, root)
        queue = MeetingMaterialJobQueue(repo)
        runner = MeetingMaterialJobRunner(queue, importer)
        set_id = repo.create_set()["id"]
        data = "保持完整文字".encode()
        item = importer.stage(set_id, "会议资料.txt", data, content_type="text/plain")
        attachment_id = item["id"]
        relative = f"meeting_material_assets/{set_id}/{attachment_id}/original.txt"
        assert len(str(root / relative)) > 260
        assert repo.get_document(attachment_id)["original_relative_path"] == relative
        path = importer.original_path(attachment_id)
        assert path.read_bytes() == data
        assert path.parent == importer.assets_dir / set_id / attachment_id
        assert importer.recover_unpublished_assets(now_seconds=time.time() + 400000) == 0

        job = queue.claim()
        result = runner._convert(job)
        assert result.status == "extracted" and result.content == data.decode()
        assert queue.finish(job, result)

        alias = path.with_name("linked.txt")
        os.link(path, alias)
        try:
            with pytest.raises(ValueError, match="hardlinked"):
                importer.original_path(attachment_id)
        finally:
            alias.unlink()

        current = repo.get_attachment(set_id, attachment_id)
        repo.delete_attachment(set_id, attachment_id, expected_revision=current["revision"])
        cleanup = queue.claim()
        assert queue.finish(cleanup, runner._cleanup(cleanup))
        assert not path.exists() and not path.parent.exists()
    finally:
        library.close()


def test_short_paths_stay_ordinary_and_deep_unc_and_utf16_paths_are_idempotent():
    short = PureWindowsPath("T:/talktrace")
    assert _windows_material_root(short) == short
    deep_unc = PureWindowsPath("//server/share", "会议" * 85)
    extended = _windows_material_root(deep_unc)
    assert str(extended).startswith("\\\\?\\UNC\\server\\share\\")
    assert _windows_material_root(extended) == extended

    # Count supplementary Unicode characters as two UTF-16 code units.
    deep_drive = short / ("🎙" * 70)
    assert str(_windows_material_root(deep_drive)).startswith("\\\\?\\T:\\")
