"""Model package delivery against two local HTTP origins and the real upload endpoint."""
from __future__ import annotations

import asyncio
import hashlib
import io
import tarfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from meeting_copilot_web_mvp import runtime_paths
from meeting_copilot_web_mvp.app import create_app
from meeting_copilot_web_mvp.asr import model_verification
from meeting_copilot_web_mvp.services import model_archive, model_catalog


URL = "/v2/models"
ID = model_catalog.MODEL_ID
FILES = {name: (name.encode() + b"\n") * 8192 for name in model_verification.SHERPA_XASR_FILES}


def package(kind="zip", bad=None):
    data = io.BytesIO()
    files = dict(FILES)
    if bad == "sha":
        files["decoder.onnx"] = b"changed"
    if bad == "slip":
        files["../outside"] = b"file"
    if bad == "missing":
        del files["tokens.txt"]
    if kind == "zip":
        with zipfile.ZipFile(data, "w") as archive:
            for name, content in files.items():
                archive.writestr("bundle/" + name, content)
    else:
        with tarfile.open(fileobj=data, mode="w:" + kind.split(".")[-1]) as archive:
            for name, content in files.items():
                item = tarfile.TarInfo("bundle/" + name)
                item.size = len(content)
                archive.addfile(item, io.BytesIO(content))
    return data.getvalue()


class Origin(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        http = self.server
        http.requests.append((self.path, self.headers.get("Range")))
        if http.mode == "503" or http.mode == "asset" and self.path != "/asset":
            self.send_error(503)
            return
        body = http.content if http.mode != "sha" else package(bad="sha")
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        cutoff = int(0.3 * len(body))
        self.wfile.write(body[:cutoff])
        if http.mode == "stall":
            http.release.wait(8)
        if http.mode not in ("stall", "truncated"):
            self.wfile.write(body[cutoff:])


@pytest.fixture
def origins(monkeypatch):
    servers = []
    for _ in range(2):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        server.content = package()
        server.url = f"http://127.0.0.1:{server.server_port}"
        server.requests, server.mode, server.release = [], "ok", threading.Event()
        server.thread = threading.Thread(target=server.serve_forever, args=(.03,), daemon=True)
        server.thread.start()
        servers.append(server)
    site, github = servers
    try:
        monkeypatch.setattr(model_catalog, "SITE_URL", site.url + "/archive")
        monkeypatch.setattr(model_catalog, "GITHUB_URL", github.url + "/archive")
        monkeypatch.setattr(model_catalog, "ASSET_URL", github.url + "/asset")
        yield site, github
    finally:
        for server in servers:
            server.release.set()
            server.shutdown()
            server.server_close()
            server.thread.join(2)


@pytest.fixture
def web(monkeypatch, tmp_path):
    for key in (runtime_paths.SHERPA_MODEL_ENV, "MEETING_COPILOT_RUNTIME_CONFIG",
                "MEETING_COPILOT_SHERPA_LAUNCH_DEFAULT", "MEETING_COPILOT_MODEL_MIRROR_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(runtime_paths, "DEFAULT_WEB_MODEL_ROOT", tmp_path / "独立 模型")
    monkeypatch.setenv("MEETING_COPILOT_DATA_DIR", str(tmp_path / "app"))
    for name, body in FILES.items():
        monkeypatch.setitem(model_verification.SHERPA_XASR_FILES, name, hashlib.sha256(body).hexdigest())
    with TestClient(create_app(data_dir=tmp_path / "data")) as client:
        yield client


def download(web, source=None):
    payload = {"model_id": ID}
    if source is not None:
        payload["source"] = source
    return web.post(URL + "/download", json=payload)


def upload(web, kind="zip", data=None, **kwargs):
    file = ("本地 模型." + kind, package(kind) if data is None else data, "application/octet-stream")
    return web.post(URL + "/import-archive", files={"file": file}, **kwargs)


def wait_for(web, stage):
    for _ in range(180):
        state = web.get(URL + "/download/" + ID).raise_for_status().json()
        if state["status"] == stage and (stage != "downloading" or state["percent"] >= 29):
            return state
        assert state["status"] in {"downloading", "extracting", "verifying"}, state
        time.sleep(.025)
    pytest.fail(f"timed out waiting for {stage}")


def clean(installed):
    root = runtime_paths.DEFAULT_WEB_MODEL_ROOT
    scratch = root / ".downloads"
    assert not scratch.exists() or not list(scratch.iterdir())
    assert not list(root.rglob("*.part"))
    assert not list(root.rglob("outside"))
    target = root / model_catalog.DIRECTORY
    if installed:
        assert {item.name: item.read_bytes() for item in target.iterdir()} == FILES
    else:
        assert not target.exists()


def test_public_sources_and_exclusive_private_override(monkeypatch):
    monkeypatch.delenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", raising=False)
    entry = model_catalog.catalog_entry()
    name = "sherpa-onnx-x-asr-960ms-streaming-zipformer-transducer-zh-en-punct-int8-2026-06-05.tar.bz2"
    assert entry["archive_name"] == name
    assert entry["files"] is model_verification.SHERPA_XASR_FILES
    assert [s["id"] for s in entry["sources"]] == ["site_mirror", "official_github"]
    assert [s["url"] for s in entry["sources"]] == [
        "https://talktrace.codexai.club/models/" + name,
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/" + name,
    ]
    assert model_catalog.download_urls() == [s["url"] for s in entry["sources"]] + [model_catalog.ASSET_URL]
    monkeypatch.setenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", "http://localhost:9000/private")
    assert model_catalog.download_urls() == ["http://localhost:9000/private/" + name]
    assert "private" not in str(model_catalog.catalog_entry())


@pytest.mark.parametrize("failure", ["503", "truncated", "sha"])
def test_auto_retries_after_failed_transfer_or_verification(web, origins, failure):
    site, official = origins
    site.mode = failure
    download(web).raise_for_status()
    state = wait_for(web, "ready")
    assert state["requested_source"] == "auto" and state["current_source"] == "official_github"
    assert state["fallback_reason"] and not state["error"]
    if failure == "sha":
        assert "SHA-256" in state["fallback_reason"]
    if failure == "503":
        assert "503" in state["fallback_reason"]
    assert site.requests == official.requests == [("/archive", None)]
    clean(True)


def test_cancel_after_thirty_percent_then_change_source_and_use_asset_fallback(web, origins):
    site, official = origins
    site.mode, official.mode = "stall", "asset"
    first = download(web, "site_mirror").raise_for_status().json()
    state = wait_for(web, "downloading")
    assert state["current_source"] == "site_mirror" and 29 <= state["percent"] <= 30
    assert len(list(runtime_paths.DEFAULT_WEB_MODEL_ROOT.rglob("*.part"))) == 1
    assert upload(web).status_code == 409
    assert web.post(f"{URL}/download/{ID}/cancel").json()["status"] == "cancelled"
    clean(False)
    second = download(web, "official_github").raise_for_status().json()
    assert second["job_id"] != first["job_id"]
    state = wait_for(web, "ready")
    assert state["current_source"] == "official_github" and state["fallback_reason"]
    assert site.requests == [("/archive", None)]
    assert official.requests == [("/archive", None), ("/asset", None)]
    clean(True)


@pytest.mark.parametrize("kind", ["tar.bz2", "tar.gz", "zip"])
def test_truncated_site_then_local_import_without_restart(web, origins, kind):
    site, official = origins
    site.mode = "truncated"
    download(web, "site_mirror").raise_for_status()
    state = wait_for(web, "failed")
    assert 29 <= state["percent"] <= 30 and not official.requests
    clean(False)
    result = upload(web, kind, data=None).raise_for_status().json()
    assert result["current_source"] == "local_archive" and result["status"] == "ready"
    assert web.get(URL + "/catalog").json()["models"][0]["status"] == "ready"
    clean(True)


@pytest.mark.parametrize(("bad", "text"), [("slip", "路径"), ("sha", "SHA-256"), ("missing", "缺少")])
def test_local_rejects_invalid_content_and_preserves_verified_install(web, bad, text):
    assert upload(web, "tar.bz2").status_code == 200
    result = upload(web, data=package(bad=bad))
    assert result.status_code == 422 and text in result.json()["detail"]["message"]
    clean(True)
    assert web.get(URL + "/catalog").json()["models"][0]["status"] == "ready"


def test_rejects_cross_origin_unsupported_fragment_or_excess(web, monkeypatch):
    assert upload(web, headers={"Origin": "https://example.org"}).status_code == 403
    assert upload(web, "bin", data=package()).status_code == 422
    assert upload(web, "zip", data=b"not a package").status_code == 422
    assert web.post(URL + "/import-archive", data={"file": "invalid"}).status_code == 422
    assert download(web, "custom").status_code == 422
    monkeypatch.setattr(model_archive, "_MAX_DOWNLOAD", 64)
    assert upload(web).status_code == 413
    clean(False)


def test_multipart_early_disconnect_cleans_upload_and_releases_job(web):
    service = web.app.state.model_manager
    prefix = (b"--fixture\r\nContent-Disposition: form-data; name=\"file\"; filename=\"test.zip\"\r\n"
              b"Content-Type: application/zip\r\n\r\n")
    events = iter([
        {"type": "http.request", "body": prefix[:35], "more_body": True},
        {"type": "http.request", "body": prefix[35:] + b"first block", "more_body": True},
        {"type": "http.disconnect"},
    ])

    async def receive():
        return next(events)

    headers = [(b"content-type", b"multipart/form-data; boundary=fixture")]
    request = Request({"type": "http", "method": "POST", "headers": headers}, receive=receive)
    with pytest.raises(model_archive.ModelArchiveError, match="中断"):
        asyncio.run(service.import_archive(request))
    clean(False)
    assert service.status()["status"] == "failed"
    assert upload(web).status_code == 200
    clean(True)


def test_invalid_form_and_truncated_compressor_footer_do_not_publish(web):
    truncated = package("tar.gz")[:-6]
    assert upload(web, "tar.gz", truncated).status_code == 422
    clean(False)
    duplicate = [("file", ("one.zip", package())), ("file", ("two.zip", package()))]
    assert web.post(URL + "/import-archive", files=duplicate).status_code == 422
    clean(False)
    file = {"file": ("pack.zip", package())}
    assert web.post(URL + "/import-archive", files=file, data={"model_id": "wrong"}).status_code == 422
    clean(False)
    assert web.post(URL + "/import-archive", files=file, data={"model_id": ID}).status_code == 200
    clean(True)


def test_replaces_incomplete_install_and_refreshes_receipt(web):
    folder = runtime_paths.DEFAULT_WEB_MODEL_ROOT / model_catalog.DIRECTORY
    folder.mkdir(parents=True)
    (folder / "tokens.txt").write_bytes(b"damaged")
    service = web.app.state.model_manager
    assert service.status()["status"] == "failed"
    result = upload(web)
    assert result.status_code == 200
    clean(True)
    ledger = model_verification._receipt_path(folder, service.data_dir)
    entries = model_verification._read_receipt(ledger)
    assert {name: entry["sha256"] for name, entry in entries.items()} == model_verification.SHERPA_XASR_FILES
    for name in FILES:
        assert entries[name]["inode"] == (folder / name).stat().st_ino
