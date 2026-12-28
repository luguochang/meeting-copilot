"""Exercise only temporary files and a loopback server, never a real model URL."""
from __future__ import annotations

import io
import stat
import tarfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from meeting_copilot_web_mvp.asr.model_verification import SHERPA_XASR_FILES
from meeting_copilot_web_mvp.services import model_archive, model_catalog


def test_catalog_uses_runtime_file_pins_and_keeps_private_mirror_local(monkeypatch):
    base = "http://127.0.0.1:9000/isolated"
    monkeypatch.setenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", base)
    info = model_catalog.catalog_entry()
    assert info["files"] is SHERPA_XASR_FILES
    assert len(info["urls"]) >= 2
    assert all(url.startswith("https://") for url in info["urls"])
    name = info["urls"][0].rsplit("/", 1)[1]
    assert model_catalog.download_urls() == [base + "/" + name]
    custom = base + "/archive.zip"
    monkeypatch.setenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", custom)
    assert model_catalog.download_urls() == [custom]


@pytest.mark.parametrize("mode", ["zip", "w:bz2", "w:gz"])
def test_extract_only_pinned_filenames(tmp_path, mode):
    part = tmp_path / "xasr_960.part"
    files = [*SHERPA_XASR_FILES, "README.md", "samples/1.wav", "unrelated.onnx"]
    if mode == "zip":
        with zipfile.ZipFile(part, "w") as bundle:
            for name in files:
                bundle.writestr("test/" + name, name.encode())
    else:
        with tarfile.open(part, mode) as bundle:
            for name in files:
                member = tarfile.TarInfo("test/" + name)
                member.size = len(name)
                bundle.addfile(member, io.BytesIO(name.encode()))
    dest = tmp_path / "测试 目录"
    model_archive._extract(part, dest, threading.Event())
    assert {p.name for p in dest.iterdir()} == set(SHERPA_XASR_FILES)
    assert all((dest / f).read_bytes() == f.encode() for f in SHERPA_XASR_FILES)


@pytest.mark.parametrize("unsafe", ["../escape", "/outside", "C:/escape", r"a\..\bad", r"\\share\dir", "x:y"])
def test_archive_rejects_unsafe_member_even_if_not_requested(tmp_path, unsafe):
    part = tmp_path / "xasr_960.part"
    with zipfile.ZipFile(part, "w") as bundle:
        bundle.writestr(unsafe, b"invalid")
    with pytest.raises(model_archive.ModelArchiveError, match="路径"):
        model_archive._extract(part, tmp_path / "staging", threading.Event())
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("format", ["symlink", "hardlink", "ziplink", "duplicate", "oversize"])
def test_no_links_duplicates_or_large_entries(tmp_path, format):
    part = tmp_path / "xasr_960.part"
    if format in ("symlink", "hardlink"):
        with tarfile.open(part, "w:bz2") as bundle:
            item = tarfile.TarInfo("tokens.txt")
            item.type = tarfile.SYMTYPE if format == "symlink" else tarfile.LNKTYPE
            item.linkname = "contents"
            bundle.addfile(item)
    else:
        with zipfile.ZipFile(part, "w") as bundle:
            if format == "ziplink":
                item = zipfile.ZipInfo("tokens.txt")
                item.create_system = 3
                item.external_attr = (stat.S_IFLNK | 0o777) << 16
                bundle.writestr(item, b"contents")
            elif format == "duplicate":
                bundle.writestr("abc/tokens.txt", b"one")
                bundle.writestr("xyz/tokens.txt", b"two")
            else:
                bundle.writestr("tokens.txt", b"12345")
    with pytest.MonkeyPatch.context() as mp:
        if format == "oversize":
            mp.setattr(model_archive, "_MAX_EXPANDED", 4)
        with pytest.raises(model_archive.ModelArchiveError):
            model_archive._extract(part, tmp_path / "staging", threading.Event())


def test_cancel_interrupts_stalled_http_body(tmp_path, monkeypatch):
    stalled, release, cancel = threading.Event(), threading.Event(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "50000")
            self.end_headers()
            self.wfile.write(b"first bytes")
            stalled.set()
            release.wait(8)

        def log_message(self, *args):
            pass

    def run():
        with pytest.raises(InterruptedError):
            model_archive.fetch_and_extract(tmp_path / "file.part", tmp_path / "stage", cancel, lambda *_: None)
        cancelled.set()

    cancelled = threading.Event()
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        url = f"http://127.0.0.1:{httpd.server_port}/test.tar.gz"
        monkeypatch.setenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", url)
        server = threading.Thread(target=httpd.serve_forever)
        worker = threading.Thread(target=run)
        server.start()
        worker.start()
        try:
            assert stalled.wait(5)
            cancel.set()
            assert cancelled.wait(2)
        finally:
            release.set()
            httpd.shutdown()
            worker.join(5)
            server.join(5)
    assert not (tmp_path / "file.part").exists()


def test_loopback_mirror_with_unreachable_system_proxy(tmp_path, monkeypatch):
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as bundle:
        for name in SHERPA_XASR_FILES:
            bundle.writestr(name, name.encode())
    expected = len(body.getvalue())

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(expected))
            self.end_headers()
            self.wfile.write(body.getvalue())

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        url = f"http://127.0.0.1:{httpd.server_port}/pack.zip"
        monkeypatch.setenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", url)
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        for name in ("HTTP_PROXY", "http_proxy"):
            monkeypatch.setenv(name, "http://127.0.0.1:1")
        server = threading.Thread(target=httpd.serve_forever)
        server.start()
        try:
            progress = []
            model_archive.fetch_and_extract(
                tmp_path / "pkg.part", tmp_path / "stage", threading.Event(), lambda *args: progress.append(args)
            )
        finally:
            httpd.shutdown()
            server.join(5)
    assert progress[0] == ("downloading", 0, expected)
    assert progress[-1] == ("extracting", expected, expected)
    assert not (tmp_path / "pkg.part").exists()
    assert {p.name for p in (tmp_path / "stage").iterdir()} == set(SHERPA_XASR_FILES)


def test_does_not_remove_or_modify_another_download(tmp_path, monkeypatch):
    monkeypatch.setenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", "http://127.0.0.1:1/")
    existing = tmp_path / "already-running.part"
    existing.write_bytes(b"original")
    with pytest.raises(model_archive.ModelArchiveError, match="其他"):
        model_archive.fetch_and_extract(existing, tmp_path / "stage", threading.Event(), lambda *_: None)
    assert existing.read_bytes() == b"original"
    assert not (tmp_path / "stage").exists()


@pytest.mark.parametrize("url", ["file:///tmp/download.zip", "https://user@mirror.test", "https://mirror.test?q=1"])
def test_rejects_unsupported_or_nonpublic_mirror_parameters(monkeypatch, url):
    monkeypatch.setenv("MEETING_COPILOT_MODEL_MIRROR_BASE_URL", url)
    with pytest.raises(ValueError, match="镜像地址无效") as exc:
        model_catalog.download_urls()
    assert url not in str(exc.value)
