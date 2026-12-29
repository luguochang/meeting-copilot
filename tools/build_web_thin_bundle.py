"""Build and verify the portable Windows x64 web ZIP without a network install."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools/thin_bundle"
FRONTEND = ROOT / "code/web_mvp/frontend_v2"
BACKEND = ROOT / "code/web_mvp/backend"
DEFAULT_VERSION = "1.2.1"
THIRD_PARTY_FILES = ("FFmpeg-GPL-3.0.txt", "ONNX-Runtime-MIT.txt", "ThirdPartyNotices.txt")
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")


def release_name(version: str) -> str:
    """Validate before using a user-supplied version in any Windows path."""
    if not _VERSION.fullmatch(version) or len(version) > 64:
        raise ValueError("版本号应为 1.2.0 或 1.2.0-rc.1 这样的格式")
    return f"talktrace-web-v{version}-win-x64"


NAME = release_name(DEFAULT_VERSION)


def bootstrap() -> None:
    """Use the project's build dependencies even if launched with another Windows Python."""
    interpreter = BACKEND / ".venv/Scripts/python.exe"
    if not interpreter.is_file():
        raise SystemExit("缺少后端构建环境，请先按项目说明准备 CPython 3.13 和项目依赖。")
    if Path(sys.executable).resolve() != interpreter.resolve() or not sys.flags.isolated:
        command = [interpreter, "-I", "-B", "-X", "utf8", Path(__file__).resolve(), *sys.argv[1:]]
        raise SystemExit(subprocess.call(command))
    sys.path.insert(0, str(ROOT))


def source_file(parent: Path, relative: Path) -> Path:
    file = parent / relative
    if not file.is_file() or file.is_symlink() or not file.resolve().is_relative_to(parent.resolve()):
        raise ValueError(f"运行文件缺失或指向目录外部 {relative}")
    return file


def frontend_index(frontend: Path) -> str:
    """Validate the exact static assets referenced by this build before staging."""
    dist = frontend / "dist"
    index = source_file(dist, Path("index.html"))
    text = index.read_text(encoding="utf-8")
    assets = re.findall(r'(?:href|src)="(/workbench-assets/[^"]+)"', text)
    if not any(item.endswith(".js") for item in assets) or not any(item.endswith(".css") for item in assets):
        raise ValueError("前端产物不完整，请先在 frontend_v2 运行 npm.cmd run build")
    for asset in assets:
        item = Path(asset.removeprefix("/workbench-assets/"))
        if not source_file(dist, item).stat().st_size:
            raise ValueError(f"前端资源为空 {item}")
    sources = [frontend / name for name in ("index.html", "package.json", "package-lock.json", "vite.config.ts")]
    sources.extend((frontend / "src").rglob("*"))
    if any(file.is_file() and file.stat().st_mtime_ns > index.stat().st_mtime_ns for file in sources):
        raise ValueError("前端源码比现有 dist 更新，请在 frontend_v2 运行 npm.cmd run build")
    if text.count("<html ") != 1:
        raise ValueError("前端入口缺少唯一 html 标签")
    return text.replace("<html ", '<html data-talktrace-edition="thin" ', 1)


def copy_tree(source: Path, destination: Path, extensions: set[str]) -> None:
    for item in sorted(source.rglob("*")):
        rel = item.relative_to(source)
        if item.suffix not in extensions or set(rel.parts) & {"tests", "test", "__pycache__", "node_modules"}:
            continue
        if item.name.startswith(("test_", "conftest.")) or item.name.endswith("_test.py"):
            continue
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_file(source, rel), target)


def notice_sources() -> dict[str, Path]:
    sources = {name: source_file(ROOT, Path(name)) for name in ("LICENSE", "NOTICE")}
    for name in THIRD_PARTY_FILES:
        key = "third-party/" + name
        sources[key] = source_file(TOOLS, Path(key))
    return sources


def stage_notices(stage: Path) -> None:
    for name, source in notice_sources().items():
        target = stage / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def notice_hashes(artifact: Path) -> dict[str, str]:
    """Verify the exact release notices after compression, and record their digests."""
    result = {}
    with zipfile.ZipFile(artifact) as archive:
        for name, source in notice_sources().items():
            if name not in archive.namelist():
                raise ValueError(f"缺少许可声明 {name}")
            data = archive.read(name)
            if not data.strip() or data != source.read_bytes():
                raise ValueError(f"许可声明为空或内容不一致 {name}")
            result[name] = hashlib.sha256(data).hexdigest()
    return result


def stage_app(stage: Path) -> None:
    from tools.thin_bundle.library import freeze_application

    index = frontend_index(FRONTEND)
    stage_notices(stage)
    app = stage / "app"
    for source in (BACKEND / "meeting_copilot_web_mvp", ROOT / "code/core/meeting_copilot_core"):
        source_file(source, Path("__init__.py"))
        copy_tree(source, app / "backend" / source.name, {".py"})
    freeze_application(stage)
    copy_tree(FRONTEND / "dist", app / "frontend",
              {".js", ".css", ".html", ".ico", ".png", ".svg", ".webp", ".woff", ".woff2"})
    (app / "frontend/index.html").write_text(index, encoding="utf-8", newline="\n")
    script = Path("asr_runtime/scripts/sherpa_onnx_stream_worker.py")
    (app / script).parent.mkdir(parents=True)
    shutil.copyfile(source_file(ROOT / "code", script), app / script)
    shutil.copyfile(source_file(TOOLS, Path("launcher.py")), app / "launcher.py")
    for name in ("启动言迹.bat", "停止言迹.bat", "使用说明.txt"):
        text = source_file(TOOLS, Path(name)).read_text(encoding="utf-8-sig")
        (stage / name).write_text(text, encoding="ascii" if name.endswith(".bat") else "utf-8-sig", newline="\r\n")


def make_zip(stage: Path, target: Path) -> None:
    """Use relative names, stable member order and timestamps, without build-machine metadata."""
    with zipfile.ZipFile(target, "x") as archive:
        for item in sorted(stage.rglob("*")):
            if item.is_dir():
                continue
            path = item.relative_to(stage)
            entry = zipfile.ZipInfo(path.as_posix())
            entry.create_system = 0
            entry.external_attr = 0x20
            entry.compress_type = zipfile.ZIP_DEFLATED
            with source_file(stage, path).open("rb") as src, archive.open(entry, "w") as out:
                shutil.copyfileobj(src, out, length=1024 * 1024)


def checked_manifest(artifact: Path) -> dict:
    from tools.thin_bundle.audit import build_manifest

    result = build_manifest(artifact)
    if not result["passed"] or any(result["scan"].values()):
        raise ValueError("禁入项扫描失败，未发布 " + json.dumps(result["violations"][:30], ensure_ascii=False))
    return result


def build(output: Path | None = None, version: str = DEFAULT_VERSION) -> dict:
    from tools.thin_bundle.runtime import check_isolated, install_runtimes

    stem = release_name(version)
    output = (output or ROOT / "artifacts/tmp" / f"release-v{version}" / "dist").resolve()
    if not output.is_relative_to(ROOT):
        raise ValueError("输出目录必须位于本仓库内")
    output.mkdir(parents=True, exist_ok=True)
    # Stage on the destination volume; failed scans never overwrite a previously accepted release.
    with tempfile.TemporaryDirectory(prefix=".talktrace-build-", dir=output) as work:
        stage = Path(work) / "bundle"
        stage_app(stage)
        runtime = install_runtimes(stage / "runtime")
        probes = {name: check_isolated(stage, name) for name in ("backend", "sherpa")}
        artifact = Path(work) / (stem + ".zip")
        make_zip(stage, artifact)
        result = checked_manifest(artifact)
        result.update(artifact=artifact.name, version=version, runtime=runtime, isolated_probes=probes,
                      notice_files=notice_hashes(artifact))
        checksum = artifact.with_suffix(".zip.sha256")
        checksum.write_bytes(f"{result['sha256']} *{artifact.name}\n".encode("ascii"))
        manifest = Path(work) / (stem + ".manifest.json")
        manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for file in (artifact, manifest, checksum):
            os.replace(file, output / file.name)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建并审计言迹 Windows x64 轻量网页版")
    parser.add_argument("--version", default=DEFAULT_VERSION, help="发行版本号，如 1.2.0")
    parser.add_argument("--output-dir", type=Path, help="默认 artifacts/tmp/release-v<version>/dist")
    args = parser.parse_args(argv)
    try:
        result = build(args.output_dir, args.version)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"构建失败，{error}", file=sys.stderr)
        return 1
    print(json.dumps({key: result[key] for key in (
        "artifact", "version", "zip_bytes", "uncompressed_bytes", "sha256", "scan", "passed",
    )}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    bootstrap()
    raise SystemExit(main())
