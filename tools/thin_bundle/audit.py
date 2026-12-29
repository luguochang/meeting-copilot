"""Audit the final portable ZIP, including the bundled Python standard library."""

from __future__ import annotations

import hashlib
import io
import re
import stat
import zipfile
from collections import Counter
from pathlib import Path, PureWindowsPath

from .library import APPLICATION, distribution_source

CATEGORIES = (
    "pytorch", "funasr", "modelscope", "torchaudio", "weights", "node", "pi",
    "tests", "dev_tools", "cache", "user_data", "dotenv", "secrets", "host_paths", "unsafe_paths",
)
_PACKAGES = {
    "pytorch": ("torch", "pytorch", "libtorch", "torchvision", "torchtext", "torchgen", "torchdata"),
    "funasr": ("funasr",),
    "modelscope": ("modelscope",),
    "torchaudio": ("torchaudio", "libtorchaudio"),
    "node": ("node", "nodejs", "npm", "npx", "node_modules"),
    "pi": ("pi", "pi_coach_bridge", "pi-coach-bridge", "pi-coding-agent", "pi-agent-core"),
    "dev_tools": ("ruff", "pip", "ensurepip", "idlelib", "tkinter", "tcl", "tk", "turtledemo"),
    "tests": ("test", "tests", "pytest", "_pytest", "conftest"),
}
_COMPONENTS = {
    key: re.compile(r"(?:^|/)(?:" + "|".join(names) + r")(?=$|[./_-])")
    for key, names in _PACKAGES.items()
}
_WEB = "app/backend/meeting_copilot_web_mvp/"
_COMPAT = {_WEB + name for name in (
    "funasr_resident.py", "asr/funasr_sidecar.py", "pi_coach_pool.py", "pi_coach_runtime.py", "pi_evidence_registry.py",
)}
# R1–R5 moved Python application code into packages whose names overlap excluded
# runtimes. Permit only the shipped first-party modules, never a directory glob.
_APP_MODULES = {
    "legacy_intelligence/pi_bridge.py", "legacy_intelligence/pi_repairs.py",
    "repositories/pi_copilot_events.py", "services/pi_copilot_tools.py",
    "services/pi_copilot_v2.py", "services/pi_host_tools.py",
    *(f"asr/adapters/funasr_legacy/{name}.py" for name in (
        "__init__", "acks", "diagnostics", "engine", "generation", "inference",
        "leases", "manager", "offline_config", "offline_io", "offline_start",
        "offline_worker", "pool", "refinement", "session", "slot", "wire",
    )),
}
_TEST_FILE = re.compile(r"(?:_tests?|\.spec|\.test)\.(?:py[co]?|js|tsx?|.*\.pyd)$")
_DATA = re.compile(r"\.(?:db(?:-wal|-shm|-journal)?|sqlite.*|log(?:\.\d+)?|wav|mp3|flac|ogg|m4a|webm)$")
_TK = re.compile(r"_?(?:tcl|tk)\d+[a-z]*\.dll|_tkinter\.pyd|tcl\d+(?:\.\d+)?")
_ARCHIVES = (".zip", ".whl", ".egg", ".pyz")
_CACHE = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".cache"}
_USER_DIRS = {"artifacts", "tmp", "output"}
_PRIVATE_FILES = {"id_rsa", "id_ed25519", "credentials.json", "secrets.json", ".npmrc", ".pypirc"}


def _path_hits(name: str, *, distribution: bool = False) -> set[str]:
    path = name.casefold().strip("/")
    parts = path.split("/")
    leaf = parts[-1]
    hits = {key for key, rule in _COMPONENTS.items() if rule.search(path)}
    if path in _COMPAT:
        hits.difference_update(("funasr", "pi"))
    if leaf.endswith((".onnx", ".pt", ".bin", ".safetensors", ".pth", ".ckpt", ".gguf")):
        hits.add("weights")
    if leaf.endswith(".node"):
        hits.add("node")
    if _TEST_FILE.search(leaf) or (leaf.startswith("_test") and leaf.endswith(".pyd")):
        hits.add("tests")
    if _CACHE.intersection(parts) or (not distribution and leaf.endswith((".pyc", ".pyo"))):
        hits.add("cache")
    if "desktop_tauri" in parts or any(p.startswith(".venv") for p in parts):
        hits.add("dev_tools")
    if ".git" in parts or "/docs/plan/" in f"/{path}/" or any(_TK.fullmatch(p) for p in parts):
        hits.add("dev_tools")
    if _USER_DIRS.intersection(parts) or _DATA.search(leaf):
        hits.add("user_data")
    if any(p.startswith(".env") or p.endswith(".env") for p in parts):
        hits.add("dotenv")
    if leaf in _PRIVATE_FILES or leaf.endswith((".key", ".pfx", ".p12", ".ppk")):
        hits.add("secrets")
    if leaf == "pyvenv.cfg":
        hits.add("host_paths")
    return hits


# Scan normalized bytes so binary files, escaped JSON and UTF-16 Windows files
# receive the same checks as source. Never put the matched text into a report.
_SECRET = re.compile(
    rb"\b(?:sk-(?!ecdsa-|ssh-)[a-z0-9_-]{12,}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,}"
    rb"|akia[a-z0-9]{16}|aiza[a-z0-9_-]{35}|hf_[a-z0-9]{24,}|bearer\s+[a-z0-9./+=_-]{16,})"
    rb"|-----begin (?:[a-z0-9]+ )*private key-----\s+[a-z0-9/+]{16,}"
    rb"""|(?:api[_-]?(?:key|token)|access[_-]?token|client[_-]?secret|secret[_-]?key)["']?\s*[:=]\s*"""
    rb"""["'][a-z0-9_./+=-]{7,}["']"""
    rb"""|\b(?:password|secret|token)["']?\s*[:=]\s*["'][a-z0-9_./+=-]{14,}["']"""
)
_ENV_SECRET = re.compile(
    rb"""(?:api[_-]?(?:key|token)|access[_-]?token|client[_-]?secret|secret[_-]?key)\s*=\s*[a-z0-9_.+-]{7,}(?=\s|$)"""
)
_MARKERS = (b"sk-", b"gh", b"akia", b"aiza", b"hf_", b"bearer", b"private key", b"api", b"secret", b"token", b"password")
_WIN_PATH = re.compile(rb"(?<![a-z0-9_%])[a-z]:/+[a-z0-9_.\x80-\xff]")
# Binary instructions can resemble "r:/-/3-" between control bytes. Require a letter in the path.
_BINARY_PATH = re.compile(rb"(?<![a-z0-9])[a-z]:/(?=[a-z0-9_. /-]{0,120}[a-z])[a-z0-9_. -]{1,64}/[a-z0-9_.-]{2,}")
_UNC = re.compile(rb"""(?:^|[\r\n"'= ])/{2,}[a-z0-9._-]{2,}/+[a-z0-9._-]""")
_POSIX_HOME = re.compile(rb"/(?:home|users)/[^/ \t\r\n<>]+/")
_ROOTS = tuple(
    path.as_posix().lower().encode("utf-8")
    for path in (Path.home(), Path(__file__).resolve().parents[2])
)
# Upstream compiler locations and stdlib examples. Never exempt a whole file.
_TOOLCHAIN = (
    b"d:/a/", b"c:/users/runneradmin/", b"d:/code/ffmpeg/", b"d:/code/pkgs/", b"w:/code/mabs/",
    b"c:/program files/common files/", b"c:/program files/openssl/", b"c:/m/b/src/",
)
_STDLIB_SAMPLES = (
    b"c:/foo", b"c:/bytecode", b"c:/somewhere", b"c:/bin", b"c:/dir", b"x:/windows",
    b"c:/a/b", b"c:/temp", b"c:/tmp", b"c:/program files",
)


def _has_host_path(path: str, data: bytes, binary: bool) -> bool:
    if any(root in data for root in _ROOTS):
        return True
    wheel = "/site-packages/" in path
    stdlib = "python313.zip!/" in path
    if b":/" in data:
        for m in (_BINARY_PATH if binary else _WIN_PATH).finditer(data):
            if (wheel or binary) and data.startswith(_TOOLCHAIN, m.start()):
                continue
            if stdlib and data.startswith(_STDLIB_SAMPLES, m.start()):
                continue
            if path.endswith("/watchfiles/filters.py") and data.startswith(b"c:/users/user/.cache", m.start()):
                continue
            if path.endswith("/click/utils.py") and data.startswith(b"c:/users/<user>/", m.start()):
                continue
            return True
    if binary or wheel or stdlib:
        return False
    return bool(_UNC.search(data) or _POSIX_HOME.search(data))


def _content_hits(path: str, payload: bytes) -> set[str]:
    hits = set()
    path = path.casefold()
    binary = path.endswith((".exe", ".dll", ".pyd", ".pyc"))
    data = payload.replace(b"\x00", b"").lower()
    if any(marker in data for marker in _MARKERS):
        if _SECRET.search(data) or (not path.endswith((".py", ".js", ".pyd", ".dll", ".exe")) and _ENV_SECRET.search(data)):
            hits.add("secrets")
        if not binary and b"private key-----" in data:
            hits.add("secrets")
    if binary or "/site-packages/" in path or "python313.zip!/" in path:
        data = data.replace(b"\\\\", b"\\")
    data = data.replace(b"\\", b"/")
    if _has_host_path(path, data, binary):
        hits.add("host_paths")
    return hits


def _unsafe_member(member: zipfile.ZipInfo, name: str, seen: set[str]) -> bool:
    path = PureWindowsPath(name)
    return (
        not name or bool(path.anchor) or ":" in name or "\x00" in member.orig_filename
        or any(p in {"", ".", ".."} or p.endswith((" ", ".")) for p in name.split("/"))
        or stat.S_ISLNK(member.external_attr >> 16)
        or name.casefold() in seen
    )


def _matches_app_source(archive, member, origin, source):
    module = origin.removeprefix(_WEB)
    if not origin.startswith(_WEB) or module not in _APP_MODULES:
        return False
    root = Path(__file__).resolve().parents[2] / "code/web_mvp/backend/meeting_copilot_web_mvp"
    expected = root / module
    if not expected.is_file() or not expected.resolve().is_relative_to(root.resolve()):
        return False
    if source is not None:  # distribution_source already verified the compiled member
        return source == expected.read_bytes()
    return member.file_size == expected.stat().st_size and archive.read(member) == expected.read_bytes()


def _scan_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, relative: str, audit: _Audit, depth: int) -> set[str]:
    hits = _content_hits(relative, member.comment + member.extra)
    if member.filename.lower().endswith(_ARCHIVES):
        if depth >= 3:
            return hits | {"unsafe_paths"}
        try:
            with zipfile.ZipFile(io.BytesIO(archive.read(member))) as child:
                audit.scan(child, relative + "!/", depth + 1)
        except zipfile.BadZipFile:
            hits.add("unsafe_paths")
        return hits
    with archive.open(member) as stream:
        tail = b""
        while part := stream.read(1024 * 1024):
            chunk = tail + part
            hits.update(_content_hits(relative, chunk))
            tail = chunk[-1024:]
    return hits


class _Audit:
    def __init__(self):
        self.files: list[dict] = []
        self.sizes: Counter[str] = Counter()
        self.violations: list[dict] = []
        self.counts = dict.fromkeys(CATEGORIES, 0)
        self.members = 0
        self.compiled = 0

    def _record(self, path: str, hits: set[str]):
        for category in sorted(hits):
            self.counts[category] += 1
            self.violations.append({"path": path, "category": category})

    def _size(self, path: str, size: int):
        self.files.append({"path": path, "bytes": size})
        parts = path.split("/")
        for i in range(1, len(parts)):
            self.sizes["/".join(parts[:i])] += size

    def scan(self, archive: zipfile.ZipFile, prefix: str = "", depth: int = 0):
        self._record(prefix or ".", _content_hits("", archive.comment))
        seen = set()
        for index, member in enumerate(archive.infolist(), 1):
            name = member.filename.replace("\\", "/").removesuffix("/")
            source = None
            if depth == 1 and name.endswith(".pyc") and member.file_size <= 4 * 1024**2 and not _unsafe_member(member, name, seen):
                source = distribution_source(prefix + name, archive.read(member))
            origin = "app/backend/" + name[:-1] if source is not None and prefix == APPLICATION + "!/" else name
            hits = _path_hits(origin, distribution=source is not None)
            if hits & {"funasr", "pi"} and _matches_app_source(archive, member, origin, source):
                hits.difference_update(("funasr", "pi"))
            if source is not None:
                self.compiled += 1
                hits.update(_content_hits(prefix + name[:-1], source))
            sensitive = _content_hits(name, name.encode())
            if _unsafe_member(member, name, seen):
                hits.add("unsafe_paths")
            seen.add(name.casefold())
            relative = prefix + (f"[member-{index}]" if sensitive or "unsafe_paths" in hits else name)
            hits.update(sensitive)
            hits.update(_scan_member(archive, member, relative, self, depth))
            self._record(relative, hits)
            if not member.is_dir():
                self.members += 1
                if not depth:
                    self._size(relative, member.file_size)


def build_manifest(zip_path: Path) -> dict:
    """Report per-member hits. ZIP size totals count nested archives once, as unpacked on disk."""
    audit = _Audit()
    with zip_path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
        with zipfile.ZipFile(handle) as archive:
            audit.scan(archive)
    return {
        "zip_bytes": zip_path.stat().st_size,
        "uncompressed_bytes": sum(item["bytes"] for item in audit.files),
        "sha256": digest,
        "sizes": dict(sorted(audit.sizes.items())),
        "top20": sorted(audit.files, key=lambda item: (-item["bytes"], item["path"]))[:20],
        "scanned_files": audit.members,
        "verified_distribution_modules": audit.compiled,
        "scan": audit.counts,
        "violations": audit.violations,
        "passed": not audit.violations,
    }
