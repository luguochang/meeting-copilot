"""Model settings, installation and live controller integration on isolated local data."""
from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from meeting_copilot_web_mvp import runtime_paths as paths
from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.asr import launch_checks, model_verification
from meeting_copilot_web_mvp.asr.engine_registry import SHERPA, engine_spec
from meeting_copilot_web_mvp.services.model_catalog import DIRECTORY, MODEL_ID

URL = "/v2/models"
PAYLOAD = {"model_id": MODEL_ID}
MIRROR = "MEETING_COPILOT_MODEL_MIRROR_BASE_URL"
FLAGS = ("MEETING_COPILOT_SHOW_EXPERIMENTAL_PI", "MEETING_COPILOT_REALTIME_COACH_ENABLED")
SAMPLE = {name: name.encode() for name in model_verification.SHERPA_XASR_FILES}


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in (*FLAGS, paths.SHERPA_MODEL_ENV, "MEETING_COPILOT_RUNTIME_CONFIG",
                 "MEETING_COPILOT_SHERPA_LAUNCH_DEFAULT", "MEETING_COPILOT_ASR_ENGINE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(paths, "DEFAULT_WEB_MODEL_ROOT", tmp_path / "初始 模型")
    monkeypatch.setenv("MEETING_COPILOT_DATA_DIR", str(tmp_path / "环境 数据"))
    for name, content in SAMPLE.items():
        monkeypatch.setitem(model_verification.SHERPA_XASR_FILES, name, hashlib.sha256(content).hexdigest())


@pytest.fixture
def web(tmp_path):
    with TestClient(create_app(data_dir=tmp_path / "本机 数据")) as client:
        yield client


def _zip(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as out:
        for key, content in files.items():
            out.writestr(key, content)
    return data.getvalue()


@pytest.fixture
def mirror(monkeypatch):
    request = threading.Event()
    release = threading.Event()
    state = dict(content=_zip(SAMPLE), delayed=False, request=request, release=release)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(state["content"])))
            self.end_headers()
            request.set()
            if state["delayed"]:
                release.wait(8)
            try:
                self.wfile.write(state["content"])
            except ConnectionError:
                pass

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setenv(MIRROR, f"http://127.0.0.1:{server.server_port}/fixture.zip")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield state
        finally:
            release.set()
            server.shutdown()
            thread.join(3)


def _wait(web):
    for _ in range(200):
        state = web.get(f"{URL}/download/{MODEL_ID}").raise_for_status().json()
        if state["status"] not in ("downloading", "verifying", "extracting"):
            return state
        time.sleep(.04)
    pytest.fail("download did not terminate")


def _install(path):
    folder = path / DIRECTORY
    folder.mkdir(parents=True)
    for name, content in SAMPLE.items():
        (folder / name).write_bytes(content)
    return folder


def test_paths_are_dynamic_and_explicit_environment_wins(tmp_path, monkeypatch):
    data, root = tmp_path / "数据", tmp_path / "语言 模型"
    assert paths.runtime_config_path(data) == data / "runtime_config.json"
    assert paths.sherpa_xasr_paths(data)[2] == paths.DEFAULT_WEB_MODEL_ROOT / DIRECTORY
    config = tmp_path / "配置 名" / "自定义.json"
    monkeypatch.setenv("MEETING_COPILOT_RUNTIME_CONFIG", str(config))
    paths.write_runtime_config(data, root)
    assert paths.runtime_config_path(data) == config
    assert "语言 模型" in config.read_text(encoding="utf-8")
    assert json.loads(config.read_bytes())["updated_at_ms"] > 0
    assert engine_spec(SHERPA).model == root / DIRECTORY
    custom = tmp_path / "环境 指定"
    monkeypatch.setenv(paths.SHERPA_MODEL_ENV, str(custom))
    assert paths.sherpa_xasr_paths()[2] == custom == engine_spec(SHERPA).model


def test_daily_launcher_default_does_not_freeze_model_or_expose_pi(tmp_path):
    env = {"MEETING_COPILOT_DATA_DIR": str(tmp_path), FLAGS[1]: "1"}
    paths.apply_sherpa_launch_default(env, tmp_path / "默认")
    launch_checks.apply_daily_defaults(env, "full")
    assert env.get(FLAGS[1]) != "1"
    assert paths.sherpa_model_path(environ=env) == tmp_path / "默认" / DIRECTORY
    paths.write_runtime_config(tmp_path, tmp_path / "下载 后")
    assert paths.sherpa_model_path(environ=env) == tmp_path / "下载 后" / DIRECTORY
    env[paths.SHERPA_MODEL_ENV] = str(tmp_path / "固定")
    assert paths.sherpa_dir_locked(environ=env)


def test_cli_checks_use_the_engine_directory(tmp_path, monkeypatch):
    data, root = tmp_path / "数据", tmp_path / "语言 模型"
    _install(root)
    paths.write_runtime_config(data, root)
    # Unknown files stay unverified until we explicitly check their digests.
    pending = launch_checks.verify_profile(tmp_path, data, {}, full=False)[DIRECTORY]
    assert set(pending) == {f"unverified:{name}" for name in SAMPLE}
    for full in (True, False):
        assert not launch_checks.verify_profile(tmp_path, data, {}, full=full)[DIRECTORY]
    monkeypatch.setenv(paths.SHERPA_MODEL_ENV, str(tmp_path / "固定"))
    assert launch_checks.verify_profile(root, data, {}, full=True)[DIRECTORY]


def test_write_failure_preserves_previous_json(tmp_path, monkeypatch):
    path = paths.runtime_config_path(tmp_path)
    path.write_text('{"other":true}', encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(paths.os, "replace", _io_failure)
        with pytest.raises(OSError):
            paths.write_runtime_config(tmp_path, tmp_path)
    assert json.loads(path.read_text()) == {"other": True}
    assert not list(tmp_path.glob(".runtime-*"))


def _io_failure(*_):
    raise PermissionError


def test_real_http_atomic_download_and_status(web, mirror):
    root = paths.DEFAULT_WEB_MODEL_ROOT
    assert web.get(f"{URL}/catalog").json()["models"][0]["status"] == "not_installed"
    mirror["delayed"] = True
    assert web.post(f"{URL}/download", json=PAYLOAD).json()["status"] == "downloading"
    assert mirror["request"].wait(4)
    assert not (root / DIRECTORY).exists()
    assert web.post(f"{URL}/download", json=PAYLOAD).status_code == 409
    assert web.put(f"{URL}/config", json={"models_dir": str(root / "other")}).status_code == 409
    mirror["release"].set()
    final = _wait(web)
    assert final["status"] == "ready" and final["percent"] == 100
    assert final["total_bytes"] == len(mirror["content"]) == final["downloaded_bytes"]
    assert {p.name: p.read_bytes() for p in (root / DIRECTORY).iterdir()} == SAMPLE
    assert not list((root / ".downloads").iterdir())
    (root / DIRECTORY / "tokens.txt").write_bytes(b"bad")
    assert web.get(f"{URL}/catalog").json()["models"][0]["status"] == "failed"


@pytest.mark.parametrize("kind", ["sha", "escape", "cancel", "network"])
def test_failure_never_publishes_partial_model(web, mirror, kind, monkeypatch):
    root = paths.DEFAULT_WEB_MODEL_ROOT
    if kind == "sha":
        mirror["content"] = _zip({**SAMPLE, "decoder.onnx": b"wrong"})
    if kind == "escape":
        mirror["content"] = _zip({**SAMPLE, "../unsafe.txt": b"no"})
    if kind == "network":
        monkeypatch.setenv(MIRROR, "http://127.0.0.1:1/closed.zip")
    mirror["delayed"] = kind == "cancel"
    web.post(f"{URL}/download", json=PAYLOAD).raise_for_status()
    if kind == "cancel":
        assert mirror["request"].wait(5)
        response = web.post(f"{URL}/download/{MODEL_ID}/cancel")
        assert response.json()["status"] == "cancelled"
    else:
        state = _wait(web)
        assert state["status"] == "failed" and state["error"]
        if kind == "sha":
            assert "SHA-256" in state["error"]
    assert not (root / DIRECTORY).exists()
    assert not list(root.rglob("unsafe.txt"))
    assert not list((root / ".downloads").iterdir())


def test_existing_model_switch_and_activation(web, tmp_path, monkeypatch):
    path = tmp_path / "已安装 模型"
    folder = _install(path)
    engine = web.app.state.asr_engines
    assert engine.status()["status"] == "failed"
    response = web.put(f"{URL}/config", json={"models_dir": str(path)})
    assert response.json()["model"]["status"] == "ready"
    assert engine._registry(SHERPA).model == folder
    assert web.get(f"{URL}/config").json()["models_dir"] == str(path)
    assert paths.read_runtime_config(tmp_path / "本机 数据")["models_dir"] == str(path)
    # Only stub the heavy process; the real recognizer is exercised by the WAV gate.
    calls = []

    class Worker:
        running = False

        def __init__(self, spec):
            calls.append(spec.model)

        def start(self):
            self.running = True

        def wait_process_ready(self, timeout):
            return self.running

        def status(self):
            return {"process_running": self.running, "process_ready": self.running}

        def shutdown(self):
            self.running = False

    monkeypatch.setattr(engine, "_factory", Worker)
    monkeypatch.setattr(engine_spec(SHERPA).__class__, "missing", lambda _: "")
    assert web.post(f"{URL}/activate", json=PAYLOAD).json()["actual_engine"] == SHERPA
    assert calls == [folder]
    assert web.put(f"{URL}/config", json={"models_dir": str(tmp_path / "other")}).is_success
    assert not engine.status()["process_running"]
    assert web.post(f"{URL}/activate", json=PAYLOAD).status_code == 422
    assert calls == [folder]


def test_invalid_locked_and_in_use_directories(web, tmp_path, monkeypatch):
    for value in ("relative", " ", str(tmp_path / "blocked" / ".." / "xx")):
        assert web.put(f"{URL}/config", json={"models_dir": value}).status_code == 422
    occupied = tmp_path / "occupied"
    occupied.write_bytes(b"test")
    assert web.put(f"{URL}/config", json={"models_dir": str(occupied)}).status_code == 422
    target = {"models_dir": str(tmp_path / "next")}
    with monkeypatch.context() as patch:
        patch.setenv(paths.SHERPA_MODEL_ENV, str(tmp_path / DIRECTORY))
        assert web.get(f"{URL}/config").json()["models_dir_locked"]
        assert web.put(f"{URL}/config", json=target).status_code == 409
    with web.app.state.asr_engines.capture():
        assert web.put(f"{URL}/config", json=target).status_code == 409
    web.post("/v2/meetings", json={"meeting_id": "active"}).raise_for_status()
    assert web.put(f"{URL}/config", json=target).status_code == 409
    assert not (tmp_path / "next").exists()


@pytest.mark.parametrize("flag", [None, *FLAGS])
def test_copilot_switch_visible_without_experimental_flags(web, monkeypatch, flag):
    if flag:
        monkeypatch.setenv(flag, "1")
    config = web.get("/providers/config").json()
    assert config["experimental_pi_visible"] is True
    assert config["realtime_coach_enabled"] is False  # no remote model configured
