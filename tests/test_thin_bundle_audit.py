"""Synthetic ZIPs exercise the final byte scan without building a runtime."""

import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest

from tools.thin_bundle.audit import build_manifest


def _archive(files: dict[str, bytes], comment: bytes = b"") -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        archive.comment = comment
    return target.getvalue()


def _report(tmp_path: Path, files: dict[str, bytes]) -> dict:
    target = tmp_path / "测试 ZIP.zip"
    target.write_bytes(_archive(files))
    return build_manifest(target)


@pytest.mark.parametrize(("category", "name"), [
    ("pytorch", "runtime/site-packages/TOrch/__init__.py"),
    ("pytorch", "runtime/site-packages/pytorch-1.0.dist-info/METADATA"),
    ("pytorch", "runtime/lib/torch_cpu.dll"),
    ("torchaudio", "runtime/lib/TorchAudio/__init__.py"),
    ("modelscope", "runtime/lib/modelscope/__init__.py"),
    ("funasr", "app/asr_runtime/scripts/funasr_worker.py"),
    ("funasr", "app/backend/meeting_copilot_web_mvp/funasr_worker.py"),
    ("weights", "models/model.ONNX"),
    ("weights", "weights/model.pt"),
    ("weights", "models/pretrained.bin"),
    ("weights", "weights/model.safetensors"),
    ("pi", "code/agent_runtime/pi_coach_bridge/index.js"),
    ("node", r"runtime\Node.EXE"),
    ("node", "app/node_modules/pkg/index.js"),
    ("dev_tools", "runtime/ruff-0.1.dist-info/METADATA"),
    ("dev_tools", ".git/config"),
    ("dev_tools", "code/desktop_tauri/src/main.rs"),
    ("dev_tools", "runtime/.venv-sherpa/Scripts/python.exe"),
    ("pi", "app/backend/meeting_copilot_web_mvp/services/pi_copilot_v2.py"),
    ("funasr", "app/backend/meeting_copilot_web_mvp/asr/adapters/funasr_legacy/engine.py"),
    ("funasr", "app/backend/meeting_copilot_web_mvp/asr/adapters/funasr_legacy/vendor.py"),
    ("dev_tools", "docs/plan/"),
    ("dev_tools", "runtime/base/tcl86t.dll"),
    ("dev_tools", "runtime/base/idlelib/zoomheight.py"),
    ("tests", "runtime/lib/pytest/__init__.py"),
    ("tests", "app/tests/fixture.py"),
    ("tests", "runtime/lib/numpy/_core/_umath_tests.cp313-win_amd64.pyd"),
    ("cache", "app/__pycache__/data.pyc"),
    ("dotenv", "app/.env"),
    ("dotenv", ".env.local"),
    ("secrets", "runtime/secrets.json"),
    ("user_data", "data/voice.db"),
    ("user_data", "data/voice.sqlite3-wal"),
    ("user_data", "data/trace.log"),
    ("user_data", "data/voice.wav"),
    ("user_data", "data/voice.mp3"),
    ("user_data", "tmp/"),
    ("user_data", "output/hello"),
    ("user_data", "artifacts/bundle"),
    ("host_paths", "runtime/pyvenv.cfg"),
    ("unsafe_paths", "../outside"),
    ("unsafe_paths", "C:/hidden"),
    ("unsafe_paths", "app/entry.py:side"),
])
def test_forbidden_member(tmp_path, category, name):
    report = _report(tmp_path, {name: b""})
    assert not report["passed"]
    assert report["scan"][category] == 1


def test_compatibility_modules_and_relative_paths_are_allowed(tmp_path):
    web = "app/backend/meeting_copilot_web_mvp/"
    report = _report(tmp_path, {
        web + "funasr_resident.py": b"engine = 'funasr'",
        web + "asr/funasr_sidecar.py": b"provider = 'torch'",
        web + "pi_coach_runtime.py": b"bridge = 'pi_coach_bridge'",
        "app/frontend/main.js": b"const placeholder = 'OPENAI_API_KEY';",
        "runtime/sherpa/python313._pth": b".\r\n../base/python313.zip\r\nsite-packages",
        "runtime/backend/site-packages/dotenv/__init__.py": b"",
        "runtime/backend/site-packages/structlog/testing.py": b"",
        "runtime/base/python313.zip": _archive({"ntpath.py": rb"defpath = '.;C:\\bin'"}),
    })
    assert report["passed"]
    assert report["violations"] == []
    assert not any(report["scan"].values())


def test_nested_entries_count_for_audit_but_do_not_inflate_extracted_size(tmp_path):
    nested = _archive({
        "tests/extra.py": b"",
        "module.py": b'ROOT = "X:/private/host/lib"',
        "utils/.env": b"",
    })
    outer = {f"app/backend/module{i:02}.py": b"a" * i for i in range(21)}
    outer["runtime/base/python313.zip"] = nested
    report = _report(tmp_path, outer)
    assert report["scan"]["tests"] == report["scan"]["host_paths"] == report["scan"]["dotenv"] == 1
    assert report["scanned_files"] == len(outer) + 3
    assert report["sizes"] == {"app": 210, "app/backend": 210, "runtime": len(nested), "runtime/base": len(nested)}
    assert report["uncompressed_bytes"] == len(nested) + 210
    assert len(report["top20"]) == 20
    assert report["top20"][0] == {"path": "runtime/base/python313.zip", "bytes": len(nested)}
    assert report["top20"][-1]["bytes"] == 2
    data = (tmp_path / "测试 ZIP.zip").read_bytes()
    assert report["zip_bytes"] == len(data)
    assert report["sha256"] == hashlib.sha256(data).hexdigest()
    assert all(v["path"].startswith("runtime/base/python313.zip!/") for v in report["violations"])


def test_scans_literal_paths_in_scripts_binaries_and_utf16(tmp_path):
    files = {
        "app/start.bat": rb'set "PYTHON=Q:\Tools\Python313\python.exe"',
        "app/launcher.py": rb'root = "X:\\machine\\workspace"',
        "app/start.cfg": rb"ROOT=\\fileserver\share\scripts",
        "app/bundle.json": rb'{"exe":"Q:\\\\offline\\\\python.exe"}',
        "runtime/backend/python313._pth": "F:/诊断 目录/site-packages".encode("utf-16le"),
        "runtime/base/python.dll": b"\0" * 10 + rb"D:\Users\Service\Lib\module.py",
        "runtime/base/python313.zip": _archive({"ntpath.py": b"'C:/bin'\nroot = 'F:/user/host'"}),
    }
    report = _report(tmp_path, files)
    assert report["scan"]["host_paths"] == len(files)
    assert "Service" not in json.dumps(report)


def test_scan_covers_long_files_boundaries_nested_comments_and_redaction(tmp_path):
    token = b"sk-" + b"0123456789abcdef" * 2
    files = {
        "static/app.js": b" " * (1024 * 1024 - 2) + token,
        "app/key.txt": b"OPENAI_API_KEY=" + token,
        "settings.json": b'{"api_key":"hidden-credential-123"}',
        "data.txt": b"-----BEGIN RSA PRIVATE KEY-----",
        "runtime/extra.zip": _archive({"normal.py": b""}, comment=token),
        token.decode() + ".txt": b"",
    }
    report = _report(tmp_path, files)
    assert report["scan"]["secrets"] == len(files)
    encoded = json.dumps(report)
    assert token.decode() not in encoded and "hidden-credential" not in encoded
    assert all(set(v) == {"path", "category"} for v in report["violations"])


def test_malformed_or_ambiguous_nested_entries_fail_closed(tmp_path):
    report = _report(tmp_path, {"app/thing.py": b"", "App/THING.py": b"", "runtime/python313.zip": b"broken"})
    assert report["scan"]["unsafe_paths"] == 2
    assert not report["passed"]


@pytest.mark.parametrize("module", ["services/pi_copilot_v2.py", "asr/adapters/funasr_legacy/engine.py"])
def test_current_app_sources_require_exact_content(tmp_path, module):
    web = "meeting_copilot_web_mvp/" + module
    src = Path(__file__).resolve().parents[1] / "code/web_mvp/backend" / web
    member = "app/backend/" + web
    assert _report(tmp_path, {member: src.read_bytes()})["passed"]
    assert not _report(tmp_path, {member: src.read_bytes() + b"# changed"})["passed"]
