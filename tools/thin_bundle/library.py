"""Read-only CPython distribution archives. Keep app sources, native modules and assets on disk."""
from __future__ import annotations

from importlib.util import MAGIC_NUMBER, source_hash
import marshal
from pathlib import Path
import sys
import zipfile

APPLICATION = "app/backend.zip"
STDLIB = "runtime/base/python313.zip"
PURE_LIB = "runtime/backend/site-packages/portable.zip"
# Only pure Python distributions which need no adjacent native library or data files.
ARCHIVED = frozenset({
    "annotated-doc", "annotated-types", "anyio", "click", "colorama", "fastapi", "h11", "httpcore",
    "httpx", "idna", "pydantic", "pypdf", "python-dotenv", "python-multipart", "starlette",
    "structlog", "typing-extensions", "typing-inspection", "uvicorn", "websocket-client",
})


def distribution_module(source: bytes, name: str) -> bytes:
    """Generate a deterministic PEP 552 module with a relative traceback filename."""
    code = compile(source, name, "exec", dont_inherit=True, optimize=0)
    # Marshal v2 avoids embedding build-process string interning decisions.
    return MAGIC_NUMBER + (1).to_bytes(4, "little") + source_hash(source) + marshal.dumps(code, 2)


def add_module(archive: zipfile.ZipFile, relative: Path, file: Path):
    name = relative.as_posix()
    entry = zipfile.ZipInfo(name + "c")
    entry.create_system = 0
    entry.external_attr = 0x20
    archive.writestr(entry, distribution_module(file.read_bytes(), name))


def freeze_application(stage: Path) -> None:
    """Build a read-only import library from the exact source tree kept for inspection."""
    backend = stage / "app/backend"
    with zipfile.ZipFile(stage / APPLICATION, "x") as archive:
        for file in sorted(backend.rglob("*.py")):
            add_module(archive, file.relative_to(backend), file)


def distribution_source(path: str, payload: bytes) -> bytes | None:
    """Only exact, reproducible modules from approved library archives are runtime code.

    Never deserialize bytecode from an arbitrary ZIP. Recompile the build source and compare bytes.
    """
    library, _, module = path.partition("!/")
    if library == APPLICATION:
        checkout = Path(__file__).resolve().parents[2]
        if module.startswith("meeting_copilot_web_mvp/"):
            root = checkout / "code/web_mvp/backend"
        elif module.startswith("meeting_copilot_core/"):
            root = checkout / "code/core"
        else:
            return None
    elif library == STDLIB:
        root = Path(sys.base_prefix) / "Lib"
    elif library == PURE_LIB:
        root = Path(__file__).resolve().parents[2] / "code/web_mvp/backend/.venv/Lib/site-packages"
    else:
        return None
    name = module.removesuffix("c")
    rel = Path(name)
    if library == STDLIB and Path(rel.parts[0]).stem not in sys.stdlib_module_names:
        return None
    if not name.endswith(".py") or rel.anchor or ".." in rel.parts or "__pycache__" in rel.parts:
        return None
    source = root / rel
    if not source.is_file() or not source.resolve().is_relative_to(root.resolve()):
        return None
    data = source.read_bytes()
    return data if payload == distribution_module(data, name) else None
