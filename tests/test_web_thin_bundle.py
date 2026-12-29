"""The Windows web artifact is checked without touching a user's runtime or starting an ASR worker."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import zipfile

import pytest

from tools import build_web_thin_bundle as bundle
from tools.thin_bundle import library, runtime


@pytest.mark.parametrize(("path", "kind"), [
    ("runtime/backend/site-packages/torch/__init__.py", "pytorch"),
    ("app/asr_runtime/models/encoder.int8.onnx", "weights"),
    ("app/backend/tests/test_workbench.py", "tests"),
    ("runtime/node.exe", "node"),
    ("code/agent_runtime/pi_coach_bridge/package.json", "pi"),
    ("runtime/sherpa/pyvenv.cfg", "host_paths"),
    ("app/.env", "dotenv"),
    ("data/old.db", "user_data"),
    ("runtime/base/__pycache__/abc.pyc", "cache"),
])
def test_forbidden_member_aborts_release(tmp_path, path, kind):
    target = tmp_path / "artifact.zip"
    with zipfile.ZipFile(target, "w") as package:
        package.writestr(path, "sample")
    with pytest.raises(ValueError, match=kind):
        bundle.checked_manifest(target)


@pytest.mark.parametrize("payload", [
    "root = " + repr(str(bundle.ROOT)),
    "home = " + str(Path.home()),
    r"python = F:\local\build\private\python.exe",
])
def test_machine_paths_are_rejected_without_disclosing_content(tmp_path, payload):
    target = tmp_path / "artifact.zip"
    with zipfile.ZipFile(target, "w") as package:
        package.writestr("app/launcher.py", payload)
    with pytest.raises(ValueError, match="host_paths") as error:
        bundle.checked_manifest(target)
    assert payload not in str(error.value)


def test_manifest_counts_and_stable_zip(tmp_path):
    tree = tmp_path / "bundle"
    (tree / "app").mkdir(parents=True)
    for i in range(25):
        (tree / "app" / f"file{i}.py").write_bytes(b"x" * (i + 1))
    first, second = tmp_path / "one.zip", tmp_path / "two.zip"
    bundle.make_zip(tree, first)
    os.utime(tree / "app/file1.py", (1200000000, 1200000000))
    bundle.make_zip(tree, second)
    assert first.read_bytes() == second.read_bytes()
    result = bundle.checked_manifest(first)
    assert result["zip_bytes"] == first.stat().st_size
    assert result["uncompressed_bytes"] == result["sizes"]["app"] == 325
    assert result["sha256"] == hashlib.sha256(first.read_bytes()).hexdigest()
    assert [item["bytes"] for item in result["top20"]] == list(range(25, 5, -1))
    assert not any(result["scan"].values()) and result["passed"]


def test_portable_paths_are_explicit_and_source_defaults_survive(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(bundle.BACKEND))
    monkeypatch.syspath_prepend(str(bundle.ROOT / "code/core"))
    from meeting_copilot_web_mvp import runtime_paths as paths
    from meeting_copilot_web_mvp.asr.engine_registry import SHERPA, engine_spec

    home = tmp_path / "全新 洁净目录" / "言迹v1.0"
    options = {
        "MEETING_COPILOT_FRONTEND_DIST": home / "app/frontend",
        "MEETING_COPILOT_SHERPA_PYTHON": home / "runtime/sherpa/python.exe",
        "MEETING_COPILOT_SHERPA_WORKER": home / "app/asr_runtime/scripts/sherpa_onnx_stream_worker.py",
        "MEETING_COPILOT_SHERPA_MODEL_DIR": home / "models/sherpa-xasr-960",
    }
    for name in options:
        monkeypatch.delenv(name, raising=False)
    assert paths.frontend_dist() == bundle.FRONTEND / "dist"
    assert paths.sherpa_xasr_paths(tmp_path)[1] == runtime.ASR / "scripts/sherpa_onnx_stream_worker.py"
    for name, value in options.items():
        monkeypatch.setenv(name, str(value))
    spec = engine_spec(SHERPA, tmp_path)
    assert [paths.frontend_dist(), spec.python, spec.worker, spec.model] == list(options.values())
    assert spec.command()[0][:4] == [str(spec.python), "-I", "-B", str(spec.worker)]


def test_frontend_rejects_missing_resources_and_stale_source(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.write_text('<html lang="zh"><script src="/workbench-assets/a.js"></script>'
                     '<link href="/workbench-assets/b.css"></html>', encoding="utf8")
    with pytest.raises(ValueError):
        bundle.frontend_index(tmp_path)
    for asset in ("a.js", "b.css"):
        (dist / asset).write_text("text", encoding="utf8")
    assert 'data-talktrace-edition="thin"' in bundle.frontend_index(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main.tsx").write_text("changed", encoding="utf8")
    os.utime(index, (1200000000, 1200000000))
    with pytest.raises(ValueError, match="npm.cmd run build"):
        bundle.frontend_index(tmp_path)


def test_no_dev_or_host_packages_in_runtime_selection():
    assert not any(runtime.runtime_member(Path(name)) for name in (
        "../Scripts/python.exe", "dist-info/RECORD", "numpy/tests/a.py", "numpy/conftest.py",
        "numpy/_core/_multiarray_tests.cp313-win_amd64.pyd", "foo/pyvenv.cfg", "anyio/pytest_plugin.py",
    ))
    assert runtime.runtime_member(Path("imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe"))


def test_build_does_not_publish_an_unsafe_archive(tmp_path, monkeypatch):
    def stage_with_user_data(stage):
        stage.mkdir()
        (stage / "history.sqlite").write_bytes(b"bad")

    monkeypatch.setattr(bundle, "ROOT", tmp_path)
    monkeypatch.setattr(bundle, "stage_app", stage_with_user_data)
    monkeypatch.setattr(runtime, "install_runtimes", lambda folder: {})
    monkeypatch.setattr(runtime, "check_isolated", lambda folder, name: {})
    output = tmp_path / "output"
    output.mkdir()
    prior = output / (bundle.NAME + ".zip")
    prior.write_bytes(b"known-good")
    with pytest.raises(ValueError, match="user_data"):
        bundle.build(output)
    assert prior.read_bytes() == b"known-good"
    assert list(output.iterdir()) == [prior]


def test_real_isolated_runtime_from_production_dependencies(tmp_path):
    assert sys.version_info[:2] == (3, 13) and sys.platform == "win32", "Use the Windows backend build environment"
    root = tmp_path / "便携 环境"
    bundle.stage_app(root)
    versions = runtime.install_runtimes(root / "runtime")["packages"]
    assert set(versions["sherpa"]) == {"numpy", "sherpa-onnx", "sherpa-onnx-core"}
    assert {"fastapi", "uvicorn", "websockets", "sounddevice"} <= set(versions["backend"])
    assert set(versions["backend"]).isdisjoint({"pip", "pytest", "ruff", "torch", "sherpa-onnx"})
    for component in versions:
        probe = runtime.check_isolated(root, component)
        assert probe["isolated"] and probe["python"].startswith("3.13.")
        if component == "backend":
            assert probe["model_upload"] and probe["sherpa_batch"]
    assert not list(root.rglob("pyvenv.cfg"))
    assert not list(root.rglob("__pycache__"))
    assert (root / "runtime/base/python313.zip").is_file()
    assert not list(root.rglob("*.pyc"))


def test_distribution_modules_must_match_source_and_not_be_loose_cache(tmp_path):
    name = "csv.py"
    source = (Path(sys.base_prefix) / "Lib" / name).read_bytes()
    data = library.distribution_module(source, name)
    for i, payload in enumerate((data, data + b"invalid")):
        child = io.BytesIO()
        with zipfile.ZipFile(child, "w") as archive:
            archive.writestr(name + "c", payload)
        output = tmp_path / f"bundle-{i}.zip"
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr(library.STDLIB, child.getvalue())
        if i:
            with pytest.raises(ValueError, match="cache"):
                bundle.checked_manifest(output)
        else:
            assert bundle.checked_manifest(output)["passed"]


def test_packaged_application_matches_runtime_sources_and_keeps_source_tree_clean(tmp_path):
    release = tmp_path / "言迹 软件"
    bundle.stage_app(release)
    backend = release / "app/backend"
    assert not list(backend.rglob("*.pyc"))
    assert not list(backend.rglob("__pycache__"))
    with zipfile.ZipFile(release / library.APPLICATION) as archive:
        assert set(archive.namelist()) == {p.relative_to(backend).as_posix() + "c" for p in backend.rglob("*.py")}
        for name in archive.namelist():
            key = library.APPLICATION + "!/" + name
            assert library.distribution_source(key, archive.read(name)) == (backend / name[:-1]).read_bytes()
    assert (release / "app/launcher.py").is_file()
    assert [file.name for file in (release / "app/asr_runtime/scripts").iterdir()] == ["sherpa_onnx_stream_worker.py"]


def test_portable_tls_preserves_five_isolated_clients_and_certificate_checks(monkeypatch):
    import ssl
    from types import SimpleNamespace
    monkeypatch.syspath_prepend(str(bundle.BACKEND))
    monkeypatch.syspath_prepend(str(bundle.ROOT / "code/core"))
    from meeting_copilot_web_mvp.services.startup import StartupMixin
    import httpx
    monkeypatch.delenv("LLM_GATEWAY_PROXY_URL", raising=False)
    state = SimpleNamespace(provider_ssl_context=httpx.create_ssl_context(trust_env=False))
    context = SimpleNamespace(app=SimpleNamespace(state=state), v2_executor=None)
    context.provider_lane_client_limits = dict(general=1, realtime=2, answer=3, deep=4, correction=5)

    async def check():
        await StartupMixin._start_v2_executor(context)
        clients = [client for name, client in vars(state).items() if name.endswith("_llm_client")]
        try:
            pools = [client._transport._pool for client in clients]
            assert len(set(pools)) == 5
            assert {pool._max_connections for pool in pools} == set(range(1, 6))
            tls, = {pool._ssl_context for pool in pools}
            assert tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED
        finally:
            for client in clients:
                await client.aclose()

    asyncio.run(check())


@pytest.mark.parametrize("version", [None, "1.1.0", "1.1.2", "1.2.0-rc.1"])
def test_release_cli_names_checksum_and_legal_notices(tmp_path, monkeypatch, version):
    """Run publication on a small fixture, keeping real notices, ZIP writer and scanner."""
    output = tmp_path / "dist"
    expected = version or "1.2.1"
    stem = f"talktrace-web-v{expected}-win-x64"
    args = ["--output-dir", str(output)]
    if version:
        args += ["--version", version]
    for name in ("LICENSE", "NOTICE"):
        (tmp_path / name).write_bytes((bundle.ROOT / name).read_bytes())

    def stage_notices(stage):
        stage.mkdir()
        bundle.stage_notices(stage)

    monkeypatch.setattr(bundle, "ROOT", tmp_path)
    monkeypatch.setattr(bundle, "stage_app", stage_notices)
    monkeypatch.setattr(runtime, "install_runtimes", lambda dest: {})
    monkeypatch.setattr(runtime, "check_isolated", lambda root, name: {"isolated": True})
    assert bundle.main(args) == 0
    assert sorted(item.name for item in output.iterdir()) == [
        stem + ".manifest.json", stem + ".zip", stem + ".zip.sha256",
    ]
    artifact = output / (stem + ".zip")
    with zipfile.ZipFile(artifact) as archive:
        for name in ("LICENSE", "NOTICE"):
            assert archive.read(name) == (tmp_path / name).read_bytes()
        for name in bundle.THIRD_PARTY_FILES:
            src = bundle.TOOLS / "third-party" / name
            assert archive.read("third-party/" + name) == src.read_bytes()
        assert archive.read("third-party/FFmpeg-GPL-3.0.txt")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert (output / (stem + ".zip.sha256")).read_bytes() == f"{digest} *{stem}.zip\n".encode("ascii")
    manifest = json.loads((output / (stem + ".manifest.json")).read_text(encoding="utf-8"))
    assert manifest["version"] == expected and manifest["artifact"] == artifact.name
    assert manifest["sha256"] == digest and manifest["passed"] and not any(manifest["scan"].values())
    assert {"LICENSE", "NOTICE", "third-party/FFmpeg-GPL-3.0.txt"} <= manifest["notice_files"].keys()


@pytest.mark.parametrize("version", ["", "v1.1.0", "1.1", "1.0.0/../other", "1.0.0\\dir", "1.0.0:abc", "1.0.0."])
def test_invalid_version_cannot_create_files(tmp_path, version):
    output = tmp_path / "dist"
    with pytest.raises(ValueError, match="版本"):
        bundle.build(output, version=version)
    assert not output.exists()


@pytest.mark.parametrize("missing", ["LICENSE", "NOTICE", *("third-party/" + n for n in bundle.THIRD_PARTY_FILES)])
def test_publication_fails_if_required_notice_is_missing(tmp_path, missing):
    package = tmp_path / "archive.zip"
    with zipfile.ZipFile(package, "w") as archive:
        for name, src in bundle.notice_sources().items():
            if name != missing:
                archive.writestr(name, src.read_bytes())
    with pytest.raises(ValueError, match="许可"):
        bundle.notice_hashes(package)
