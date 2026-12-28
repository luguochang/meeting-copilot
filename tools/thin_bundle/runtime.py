"""Build an isolated Windows CPython pair from the project's production dependency graphs."""
from __future__ import annotations

import base64
import hashlib
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tomllib
import zipfile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from .library import ARCHIVED, add_module

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "code/web_mvp/backend"
ASR = ROOT / "code/asr_runtime"
SITES = {
    "backend": BACKEND / ".venv/Lib/site-packages",
    "sherpa": ASR / ".venv-sherpa/Lib/site-packages",
}
XASR_PACKAGES = {"sherpa-onnx", "sherpa-onnx-core", "numpy"}
EXCLUDE_STDLIB = {
    "test", "tests", "idlelib", "tkinter", "turtle", "turtledemo", "venv", "ensurepip",
    "site-packages", "_pyrepl", "__phello__", "unittest", "pydoc_data", "antigravity",
}
RUNTIME_FILES = ("python.exe", "python3.dll", "python313.dll", "vcruntime140.dll", "vcruntime140_1.dll")


def production_requirements(component: str) -> list[Requirement]:
    if component == "backend":
        project = tomllib.loads((BACKEND / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        return [Requirement(item) for item in project["dependencies"]]
    lines = (ASR / "scripts/requirements-xasr-cpu.lock").read_text(encoding="utf-8").splitlines()
    packages = [Requirement(line.split()[0]) for line in lines if line.strip() and not line.lstrip().startswith("#")]
    if {canonicalize_name(item.name) for item in packages} != XASR_PACKAGES:
        raise ValueError("轻量识别运行时清单与 CPU 锁定依赖不一致")
    return packages


def resolve(component: str) -> dict[str, metadata.Distribution]:
    """Follow only active Windows dependencies, including requested extras such as uvicorn[standard]."""
    installed = {canonicalize_name(d.name): d for d in metadata.distributions(path=[str(SITES[component])])}
    pending = production_requirements(component)
    selected = {}
    seen = set()
    while pending:
        req = pending.pop()
        name = canonicalize_name(req.name)
        dist = installed.get(name)
        if not dist or dist.version not in req.specifier:
            raise RuntimeError(f"{component} 构建环境缺少匹配的依赖 {req}")
        selected[name] = dist
        for extra in req.extras or {""}:
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            for child in map(Requirement, dist.requires or []):
                if not child.marker or child.marker.evaluate({"extra": extra}):
                    pending.append(child)
    if component == "sherpa" and set(selected) != XASR_PACKAGES:
        raise ValueError("轻量识别依赖超出 CPU 锁定清单")
    return selected


def runtime_member(item: Path) -> bool:
    """Keep executable modules, runtime resources and licenses, never scripts installed outside the site."""
    if item.is_absolute() or item.drive or set(item.parts) & {"..", "test", "tests", "__pycache__"}:
        return False
    if item.parts[0].endswith(".dist-info"):
        return item.name == "METADATA" or "licenses" in item.parts or item.name.upper().startswith(("LICENSE", "NOTICE"))
    if item.name.startswith(("test_", "conftest.", "pytest_")) or item.name.endswith(("_test.py", "_tests.py")):
        return False
    if "_tests." in item.name or item.name in {"testclient.py", "pytest_plugin.py"}:
        return False
    if item.parts[0] == "numpy" and set(item.parts) & {"testing", "f2py", "distutils", "_pyinstaller", "_examples"}:
        return False
    if item.suffix == ".exe":
        return item.parts[0] == "imageio_ffmpeg" and item.name.startswith("ffmpeg-win-x86_64-")
    return item.suffix in {".py", ".pem", ".pyd", ".dll"}


def verified_member(site: Path, item: metadata.PackagePath) -> Path:
    src = site / item
    if not src.resolve(strict=True).is_relative_to(site.resolve()):
        raise ValueError(f"依赖文件越界 {item}")
    if item.hash:
        digest = hashlib.new(item.hash.mode, src.read_bytes()).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != item.hash.value:
            raise ValueError(f"安装文件与 wheel RECORD 不一致 {item}")
    return src


def copy_production_site(component: str, directory: Path) -> dict[str, str]:
    selected = resolve(component)
    site = directory / "site-packages"
    site.mkdir()
    from contextlib import nullcontext

    archive = zipfile.ZipFile(site / "portable.zip", "w") if component == "backend" else nullcontext()
    with archive as library:
        for name, dist in sorted(selected.items()):
            if not dist.files:
                raise ValueError(f"{name} 缺少安装清单")
            for item in sorted(dist.files):
                if not runtime_member(Path(item)):
                    continue
                source = verified_member(SITES[component], item)
                if library and name in ARCHIVED and item.suffix == ".py":
                    add_module(library, Path(item), source)
                else:
                    out = site / item
                    out.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, out)
    return {name: dist.version for name, dist in sorted(selected.items())}


def stdlib_files(lib: Path):
    for child in sorted(lib.iterdir()):
        if child.stem in EXCLUDE_STDLIB or child.stem not in sys.stdlib_module_names:
            continue
        if child.is_file():
            if child.suffix == ".py":
                yield child
            continue
        for file in sorted(child.rglob("*.py")):
            if not (set(file.relative_to(lib).parts) & EXCLUDE_STDLIB):
                yield file


def base_runtime(destination: Path) -> None:
    if sys.version_info[:2] != (3, 13) or sysconfig.get_platform() != "win-amd64":
        raise RuntimeError("请使用 Windows x64 CPython 3.13 构建")
    base = Path(sys.base_prefix)
    dlls = destination / "base/DLLs"
    dlls.mkdir(parents=True)
    shutil.copyfile(base / "LICENSE.txt", destination / "base/LICENSE.txt")
    for file in sorted((base / "DLLs").iterdir()):
        if file.suffix not in {".pyd", ".dll"} or file.name.startswith(("tk", "tcl", "_tk", "_test", "_ctypes_test")):
            continue
        shutil.copyfile(file, dlls / file.name)
    lib = base / "Lib"
    with zipfile.ZipFile(destination / "base/python313.zip", "w") as archive:
        for file in stdlib_files(lib):
            add_module(archive, file.relative_to(lib), file)


def install_runtimes(destination: Path) -> dict:
    base_runtime(destination)
    versions = {}
    for component in SITES:
        directory = destination / component
        directory.mkdir()
        for name in RUNTIME_FILES:
            shutil.copyfile(Path(sys.base_prefix) / name, directory / name)
        paths = [".", "../base/DLLs", "../base/python313.zip", "site-packages"]
        if component == "backend":
            paths.extend(["site-packages/portable.zip", "../../app/backend.zip"])
        (directory / "python313._pth").write_text("\n".join(paths) + "\n", encoding="ascii")
        versions[component] = copy_production_site(component, directory)
    return {"cpython": sys.version.split()[0], "packages": versions}


def isolated_env() -> dict[str, str]:
    keys = {"SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "NUMBER_OF_PROCESSORS"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keys}
    system = Path(os.environ["SYSTEMROOT"])
    env.update(PATH=os.pathsep.join(map(str, (system / "System32", system))), PYTHON_DOTENV_DISABLED="1")
    return env


def check_isolated(root: Path, component: str) -> dict:
    """Probe the staged executable itself, with import isolation identical to the worker command."""
    program = root / "runtime" / component / "python.exe"
    imports = {
        "sherpa": "import numpy, sherpa_onnx; assert sherpa_onnx.OnlineRecognizer",
        "backend": (
            "import fastapi, uvicorn, httpx, sounddevice, pydantic, pypdf, dotenv, python_multipart, "
            "structlog, websocket, websockets, sqlite3, ssl, imageio_ffmpeg, yaml, watchfiles, httptools; "
            "from email.mime.multipart import MIMEMultipart; "
            "from python_multipart.multipart import MultipartParseError, MultipartParser, parse_options_header; "
            "assert Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve().is_relative_to(root)"
        ),
    }
    blocked = ["torch", "funasr", "modelscope", "torchaudio", "pytest", "pip"]
    blocked += ["fastapi"] if component == "sherpa" else ["sherpa_onnx", "numpy"]
    features = {}
    if component == "backend" and (root / "app/backend.zip").is_file():
        imports["backend"] += (
            "; from meeting_copilot_web_mvp.services import model_upload, sherpa_batch_transcribe; "
            "assert model_upload.MultipartParser is MultipartParser; "
            "assert sherpa_batch_transcribe.PROVIDER == 'sherpa_xasr_960_batch'; "
            "assert all(Path(m.__file__).is_relative_to(root / 'app/backend.zip') "
            "for m in (model_upload, sherpa_batch_transcribe))"
        )
        features = {"model_upload": True, "sherpa_batch": True}
    probe = "\n".join([
        "import sys, json, importlib.util; from pathlib import Path",
        "root = Path(sys.executable).resolve().parents[2]",
        "assert sys.flags.isolated and sys.dont_write_bytecode",
        "assert all(Path(p).resolve().is_relative_to(root) for p in sys.path)",
        imports[component],
        f"assert all(importlib.util.find_spec(n) is None for n in {blocked!r})",
        "print(json.dumps(dict(isolated=True, python=sys.version.split()[0])))",
    ])
    # Match the launcher's private home without inheriting a developer profile or any caches.
    env = isolated_env()
    env.update(HOME=str(root / "data"), USERPROFILE=str(root / "data"))
    completed = subprocess.run([program, "-I", "-B", "-c", probe], cwd=root, env=env,
                               capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    if completed.returncode:
        raise RuntimeError(f"{component} 隔离导入失败 ({completed.returncode})\n{completed.stderr[-1600:]}")
    return {**json.loads(completed.stdout), **features}
