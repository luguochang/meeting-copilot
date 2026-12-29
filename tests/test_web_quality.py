"""Distribution must not silently lose recognition, refinement, or Pi."""
import importlib.util
from pathlib import Path
import sys
import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("web_quality", ROOT / "tools/web_quality.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def test_quality_profile_overrides_low_quality_inherited_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_REFINER_POLICY", "online_only")
    monkeypatch.setenv("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "direct")
    monkeypatch.setenv("MEETING_COPILOT_FUNASR_ENGINE", "onnx")
    monkeypatch.setenv("MEETING_COPILOT_FUNASR_PYTHONPATH", "/developer-only/preview")
    monkeypatch.setenv("MEETING_COPILOT_RUNTIME_MANIFEST", "/another/app/manifest.json")
    env = tool.quality_environment(tmp_path / "models", tmp_path / "data")
    assert env["MEETING_COPILOT_REALTIME_REFINER_POLICY"] == "prewarm"
    assert env["MEETING_COPILOT_REALTIME_COACH_RUNTIME"] == "pi"
    assert env["MEETING_COPILOT_FUNASR_ENGINE"] == "pytorch"
    assert "MEETING_COPILOT_FUNASR_PYTHONPATH" not in env
    assert "MEETING_COPILOT_RUNTIME_MANIFEST" not in env
    assert env["MEETING_COPILOT_SOURCE_RUNTIME"] == "1"
    assert env["MEETING_COPILOT_FILE_ASR_MODEL_DIR"] == env["MEETING_COPILOT_REALTIME_REFINER_MODEL"]
    assert env["MEETING_COPILOT_FILE_ASR_VAD_MODEL_DIR"] == env["MEETING_COPILOT_DIARIZATION_VAD_DIR"]


def test_profile_does_not_invent_provider_or_free_pricing(monkeypatch, tmp_path):
    monkeypatch.delenv("LLM_GATEWAY_API_KEY", raising=False)
    monkeypatch.delenv("LLM_CORRECTION_PRICING_MODE", raising=False)
    env = tool.quality_environment(tmp_path, tmp_path)
    assert "LLM_GATEWAY_API_KEY" not in env
    assert "LLM_CORRECTION_PRICING_MODE" not in env


def test_missing_and_corrupt_model_files_are_distinguished(tmp_path):
    model = {"files": {"model.pt": "0" * 64}}
    assert tool.model_errors(tmp_path, model) == ["missing:model.pt"]
    (tmp_path / "model.pt").write_bytes(b"incomplete download")
    assert tool.model_errors(tmp_path, model) == ["sha256_mismatch:model.pt"]
    model["files"]["model.pt"] = tool.sha256(tmp_path / "model.pt")
    assert tool.model_errors(tmp_path, model) == []


def test_download_reuses_only_verified_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(tool, "ASR_ROOT", tmp_path / "asr")
    interpreter = tool.python_in(tool.ASR_ROOT / ".venv-funasr")
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    cached = tmp_path / "cache/vendor/model"
    cached.mkdir(parents=True)
    (cached / "model.pt").write_bytes(b"verified weights")
    models = {"online": {"model_id": "vendor/model", "files": {"model.pt": tool.sha256(cached / "model.pt")}}}
    monkeypatch.setattr(tool, "model_specs", lambda: models)
    monkeypatch.setattr(tool.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not download")))
    tool.download_models(tmp_path / "models", tmp_path / "cache")
    assert (tmp_path / "models/online/model.pt").read_bytes() == b"verified weights"


def test_incomplete_profile_refuses_to_start(monkeypatch, tmp_path):
    monkeypatch.setattr(tool, "doctor", lambda *a: {"ready": False, "checks": []})
    monkeypatch.setattr(tool.sys, "argv", ["web_quality.py", "start", "--data-dir", str(tmp_path)])
    monkeypatch.setattr(tool.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not start")))
    assert tool.main() == 1


def test_live_models_reuse_verified_local_folder_before_requiring_downloader(monkeypatch, tmp_path):
    source = tmp_path / "existing/online"
    source.mkdir(parents=True)
    (source / "model.pt").write_bytes(b"verified")
    spec = {"model_id": "vendor/model", "files": {"model.pt": tool.sha256(source / "model.pt")}}
    monkeypatch.setattr(tool, "model_specs", lambda: {"online": spec, "offline": spec})
    monkeypatch.setattr(tool, "ASR_ROOT", tmp_path / "no-interpreter")
    target = tmp_path / "new"
    tool.download_models(target, source.parent, profile="live", local_only=True)
    assert (target / "online/model.pt").read_bytes() == b"verified"
    assert not (target / "offline").exists()
    (target / "online/model.pt").write_bytes(b"damaged")
    with pytest.raises(RuntimeError, match="online.*sha256_mismatch"):
        tool.download_models(target, tmp_path / "absent", profile="live", local_only=True)


def test_live_doctor_checks_live_assets_but_never_loads_pi(monkeypatch, tmp_path):
    frontend = tmp_path / "code/web_mvp/frontend_v2/dist/index.html"
    frontend.parent.mkdir(parents=True)
    frontend.touch()
    model = tmp_path / "models/online/model.pt"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"verified")
    spec = {"files": {"model.pt": tool.sha256(model)}}
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "model_specs", lambda: {"online": spec, "offline": spec})
    commands = []
    def run(command, **kwargs):
        commands.append(command)
        assert "node" not in Path(command[0]).name
        return tool.subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(tool.subprocess, "run", run)
    report = tool.doctor(model.parents[1], tmp_path / "data", "live")
    assert report["ready"] and report["runtime"] == "direct" and report["refiner_policy"] == "online_only"
    assert {item["name"] for item in report["checks"]} == {"frontend", "model.online", "backend", "asr.dependencies"}
    assert len(commands) == 2
    model.unlink()
    report = tool.doctor(model.parents[1], tmp_path / "data", "live")
    assert not report["ready"]
    assert next(item["detail"] for item in report["checks"] if item["name"] == "model.online") == "missing:model.pt"


def test_bad_download_preserves_target_and_stops_before_launch(monkeypatch, tmp_path):
    target = tmp_path / "models/online"
    target.mkdir(parents=True)
    (target / "model.pt").write_bytes(b"user's previous model")
    monkeypatch.setattr(tool, "ASR_ROOT", tmp_path / "asr")
    interpreter = tool.python_in(tool.ASR_ROOT / ".venv-funasr")
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    monkeypatch.setattr(tool, "model_specs", lambda: {"online": {
        "model_id": "vendor/model", "revision": "v1", "files": {"model.pt": "0" * 64},
    }})
    def invalid_download(command, **kwargs):
        assert command[0] == str(interpreter)
        Path(command[5], "model.pt").write_bytes(b"incomplete")
    monkeypatch.setattr(tool.subprocess, "run", invalid_download)
    monkeypatch.setattr(tool.sys, "argv", ["web_quality.py", "start", "--profile", "live",
        "--prepare-models", "--model-root", str(target.parent), "--cache-root", str(tmp_path / "cache")])
    with pytest.raises(RuntimeError, match="sha256_mismatch"):
        tool.main()
    assert (target / "model.pt").read_bytes() == b"user's previous model"


def test_live_start_can_prepare_then_check_before_launch(monkeypatch, tmp_path):
    monkeypatch.delenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", raising=False)
    calls = []
    monkeypatch.setattr(tool.sys, "argv", ["web_quality.py", "start", "--profile", "live",
                        "--prepare-models", "--local-only", "--model-root", str(tmp_path)])
    def install(model_root, cache_root, profile, local_only):
        assert model_root == tmp_path and profile == "live" and local_only is True
        calls.append("install")
    monkeypatch.setattr(tool, "download_models", install)
    def doctor(model_root, data_dir, profile):
        calls.append("check")
        return {"ready": True}
    monkeypatch.setattr(tool, "doctor", doctor)
    def start(command, **kwargs):
        assert command[command.index("--realtime-refiner-policy") + 1] == "online_only"
        assert kwargs["env"]["MEETING_COPILOT_REALTIME_COACH_RUNTIME"] == "direct"
        assert "MEETING_COPILOT_REALTIME_COACH_ENABLED" not in kwargs["env"]
        assert kwargs["env"]["MEETING_COPILOT_PI_BRIDGE_PREWARM"] == "0"
        calls.append("start")
        return tool.subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(tool.subprocess, "run", start)
    assert tool.main() == 0
    assert calls == ["install", "check", "start"]


@pytest.mark.parametrize("legacy", [False, True])
def test_doctor_handles_utf8_dependency_output_on_legacy_windows_locale(monkeypatch, tmp_path, legacy):
    monkeypatch.setenv("MEETING_COPILOT_COACH_RUNTIME", "pi_legacy" if legacy else "")
    monkeypatch.delenv("MEETING_COPILOT_REALTIME_COACH_ENABLED", raising=False)
    if not legacy:
        monkeypatch.setattr(tool.shutil, "which", lambda name: pytest.fail(f"unexpected discovery: {name}"))
    frontend = tmp_path / "code/web_mvp/frontend_v2/dist/index.html"
    frontend.parent.mkdir(parents=True)
    frontend.touch()
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "model_specs", lambda: {})
    real_run = tool.subprocess.run
    outputs = []
    script = (
        "import sys; sys.stdout.buffer.write("
        + repr("本地语音预热中…\n".encode("utf-8"))
        + "); sys.stderr.buffer.write(b'\\xae')"
    )

    def run_dependency_probe(command, **kwargs):
        # Simulate a GBK Windows host while retaining actual subprocess decoding.
        kwargs.setdefault("encoding", "cp936")
        kwargs.setdefault("errors", "strict")
        result = real_run([sys.executable, "-c", script], **kwargs)
        outputs.append(result)
        return result

    monkeypatch.setattr(tool.subprocess, "run", run_dependency_probe)
    report = tool.doctor(tmp_path / "models", tmp_path / "data")
    assert report["ready"] is True
    assert len(outputs) == (4 if legacy else 2)
    assert report["copilot_engine"] == ("pi_legacy" if legacy else "python")
    assert report["realtime_coach_enabled"] is None  # doctor cannot know the user's saved preference
    assert all(result.stdout == "本地语音预热中…\n" for result in outputs)
    assert all(result.stderr == "\ufffd" for result in outputs)
