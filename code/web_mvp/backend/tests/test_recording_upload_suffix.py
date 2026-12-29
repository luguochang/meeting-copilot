"""Check that both HTTP routes reject non-media before application staging."""
import tempfile
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from meeting_copilot_web_mvp import audio_assets, batch_transcribe
from meeting_copilot_web_mvp.app import create_app


@pytest.mark.parametrize("route", ["/v2/meetings/import-audio", "/live/asr/transcribe-file/sessions"])
def test_reject_non_media_before_staging(route, tmp_path):
    closed = []
    close = UploadFile.close

    async def record_close(upload):
        await close(upload)
        closed.append(upload.file.closed)

    forbidden = Mock(side_effect=AssertionError("Recording entered application staging"))
    with TestClient(create_app(data_dir=tmp_path)) as client, pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(UploadFile, "close", record_close)
        monkeypatch.setattr(audio_assets, "safe_audio_path", forbidden)
        monkeypatch.setattr(tempfile, "mkstemp", forbidden)
        monkeypatch.setattr(batch_transcribe, "inspect_file_asr", forbidden)
        names = [f"会议.wav.{ext}" for ext in ("exe", "BAT", "ps1", "html", "js", "py", "txt", "sh")]
        names += ["无扩展名", "样例.dat", "x" * 251 + ".wav.exe"]
        for name in names:
            response = client.post(route, files={"file": (name, b"invalid", "audio/wav")})
            assert response.status_code == 422
            assert "音视频" in response.json()["detail"]
        forbidden.assert_not_called()
        assert closed == [True] * len(names)
        assert not (tmp_path / "audio_assets").exists() or not list((tmp_path / "audio_assets").iterdir())


@pytest.mark.parametrize("suffix", "wav mp3 m4a aac flac ogg opus webm mp4 wma amr mov mkv".split())
def test_recording_upload_accepts_supported_extensions(suffix):
    from meeting_copilot_web_mvp.services.file_import_upload import recording_suffix

    assert recording_suffix(f"中文 录音.{suffix.upper()}") == f".{suffix}"
