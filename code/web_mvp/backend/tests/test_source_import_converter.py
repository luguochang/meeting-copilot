"""The source workbench and web_quality should allow the same bundled converter."""
from pathlib import Path

import pytest

from meeting_copilot_web_mvp import batch_transcribe, runtime_paths
from meeting_copilot_web_mvp.asr import workbench_environment as launch


@pytest.mark.parametrize(
    "manifest,override,allowed", [(False, None, True), (True, None, False), (False, "0", False)]
)
def test_workbench_converter_is_local_to_source_checkout(tmp_path, monkeypatch, manifest, override, allowed):
    key = "MEETING_COPILOT_SOURCE_RUNTIME"
    monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("MEETING_COPILOT_RUNTIME_MANIFEST", raising=False)
    if manifest:
        monkeypatch.setenv("MEETING_COPILOT_RUNTIME_MANIFEST", str(tmp_path / "runtime.json"))
    if override:
        monkeypatch.setenv(key, override)
    monkeypatch.setattr(runtime_paths, "DEFAULT_WEB_MODEL_ROOT", tmp_path / "models")
    monkeypatch.setattr(launch, "_refiner_paths", lambda *args: None)
    env = launch.build_child_env(
        repo_root=tmp_path, backend_root=tmp_path, core_root=tmp_path, data_dir=tmp_path / "data",
        managed=True, provider_mode="safe", realtime_refiner_policy=None, correction_pricing_mode=None,
        realtime_coach_cutoff_ms=None,
    )
    converter = Path(__file__).resolve().parents[1] / ".venv" / "Lib" / "imageio_ffmpeg" / "ffmpeg.exe"
    permitted = batch_transcribe._source_runtime_path_allowed(converter, env, "converter")
    assert permitted is allowed
    assert not batch_transcribe._source_runtime_path_allowed(tmp_path / "ffmpeg.exe", env, "converter")
