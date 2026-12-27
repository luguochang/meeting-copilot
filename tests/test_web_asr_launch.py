"""Regression checks for the model-free daily workbench launch."""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _load_tool(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


quality = _load_tool("web_quality")
launcher = _load_tool("workbench_server")
ledger = quality.model_verification


@pytest.fixture
def assets(tmp_path):
    models = tmp_path / "语音 模型"
    models.mkdir()
    files = {}
    for name in ("encoder.onnx", "decoder.onnx"):
        target = models / name
        target.write_bytes(name.encode("ascii"))
        files[name] = ledger.sha256(target)
    return models, files, tmp_path / "临时 数据"


def _count_hashes(monkeypatch):
    digest = ledger.sha256
    visited = []

    def counted(path):
        visited.append(path.name)
        return digest(path)

    monkeypatch.setattr(ledger, "sha256", counted)
    return visited


def test_first_start_defers_unknown_models_until_verified_then_reuses_receipt(assets, monkeypatch):
    visited = _count_hashes(monkeypatch)
    assert ledger.verify_model(*assets, defer_new=True) == [
        "unverified:encoder.onnx", "unverified:decoder.onnx",
    ]
    assert not visited
    assert ledger.verify_model(*assets) == []
    assert visited == list(assets[1])
    visited.clear()
    assert ledger.verify_model(*assets, defer_new=True) == []
    assert ledger.verify_model(*assets) == []
    assert not visited
    assert ledger.verify_model(*assets, force=True) == []
    assert visited == list(assets[1])


@pytest.mark.parametrize("change", ["size", "mtime", "pin"])
def test_only_changed_entries_are_rehashed_before_reuse(assets, monkeypatch, change):
    models, files, _ = assets
    assert ledger.verify_model(*assets) == []
    visited = _count_hashes(monkeypatch)
    path = models / "encoder.onnx"
    original = path.stat().st_mtime_ns
    if change == "pin":
        files[path.name] = "0" * 64
    elif change == "size":
        path.write_bytes(b"bad")
        os.utime(path, ns=(original, original))
    else:
        path.write_bytes(b"x" * path.stat().st_size)
        os.utime(path, ns=(original, original + 2_000_000_000))
    assert ledger.verify_model(*assets, defer_new=True) == ["sha256_mismatch:encoder.onnx"]
    assert visited == [path.name]
    assert ledger.verify_model(*assets) == ["sha256_mismatch:encoder.onnx"]


def test_broken_ledger_is_never_an_integrity_pass(assets, monkeypatch):
    assert ledger.verify_model(*assets) == []
    receipt = next((assets[2] / "model-verification").iterdir())
    receipt.write_text("{", "utf8")
    visited = _count_hashes(monkeypatch)
    assert len(ledger.verify_model(*assets, defer_new=True)) == 2
    assert visited == []
    assert ledger.verify_model(*assets) == []
    assert visited == list(assets[1])


def test_changed_while_hashing_never_receives_a_positive_receipt(assets, monkeypatch):
    digest = ledger.sha256

    def racing(path):
        old = digest(path)
        if path.name == "encoder.onnx":
            path.write_bytes(b"truncated")
        return old

    monkeypatch.setattr(ledger, "sha256", racing)
    assert ledger.verify_model(*assets) == ["changed_during_verification:encoder.onnx"]
    assert ledger.verify_model(*assets, defer_new=True) == ["unverified:encoder.onnx"]


def test_web_quality_start_without_models_still_launches_once(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(quality, "ROOT", tmp_path)
    for target in (tmp_path / "code/web_mvp/frontend_v2/dist/index.html",
                   quality.python_in(tmp_path / "code/web_mvp/backend/.venv")):
        target.parent.mkdir(parents=True)
        target.touch()
    root = tmp_path / "空 目录"
    monkeypatch.setattr(sys, "argv", ["web_quality.py", "start", "--model-root", str(root),
                                     "--data-dir", str(tmp_path / "数据"), "--port", "18734"])
    monkeypatch.delenv("MEETING_COPILOT_REALTIME_REFINER_POLICY", raising=False)
    monkeypatch.delenv("MEETING_COPILOT_PI_BRIDGE_PREWARM", raising=False)
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert command[1].endswith("workbench_server.py")
        assert kwargs["env"]["MEETING_COPILOT_SHERPA_MODEL_DIR"] == str(root / "sherpa-xasr-960")
        assert kwargs["env"]["MEETING_COPILOT_REALTIME_REFINER_POLICY"] == "on_demand"
        assert kwargs["env"]["MEETING_COPILOT_PI_BRIDGE_PREWARM"] == "0"
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert quality.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ready"] and len(calls) == 1
    assert "missing:decoder.onnx" in report["models"]["sherpa-xasr-960"]


def test_explicit_verification_runs_full_checks_and_blocks_bad_installation(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["web_quality.py", "start", "--verify-models",
                                     "--model-root", str(tmp_path), "--data-dir", str(tmp_path)])
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", run)
    assert quality.main() == 1
    assert all(not cmd[1].endswith("workbench_server.py") for cmd in calls)
    assert any("import funasr,torch" in str(cmd) for cmd in calls)


@pytest.mark.parametrize("mode", ["inherit", "safe"])
def test_managed_workbench_uses_deployed_model_paths_and_lazy_defaults(tmp_path, monkeypatch, mode):
    for key in ("MEETING_COPILOT_REALTIME_REFINER_POLICY", "MEETING_COPILOT_PI_BRIDGE_PREWARM",
                "MEETING_COPILOT_SHERPA_MODEL_DIR", "MEETING_COPILOT_FUNASR_MODEL_DIR",
                "MEETING_COPILOT_RUNTIME_MANIFEST"):
        monkeypatch.delenv(key, raising=False)
    env = launcher.build_child_env(data_dir=tmp_path, provider_mode=mode, managed=True)
    assert env["MEETING_COPILOT_REALTIME_REFINER_POLICY"] == "on_demand"
    assert env["MEETING_COPILOT_PI_BRIDGE_PREWARM"] == "0"
    assert Path(env["MEETING_COPILOT_SHERPA_MODEL_DIR"]) == quality.DEFAULT_MODELS / "sherpa-xasr-960"
    assert Path(env["MEETING_COPILOT_FUNASR_MODEL_DIR"]) == quality.DEFAULT_MODELS / "online"
