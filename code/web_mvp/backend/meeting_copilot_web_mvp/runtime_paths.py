"""Shared source-tree defaults and packaged runtime path resolution."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from .local_runtime_paths import (
    COMPONENT_INVENTORY_SCHEMA,
    RUNTIME_MANIFEST_ENV,
    RUNTIME_MANIFEST_SCHEMA,
    RuntimeEnvironmentResolution,
    RuntimeManifest,
    RuntimePathResolution,
    manifest_value,
    packaged_funasr_environment,
    read_runtime_manifest,
    resolve_manifest_component,
    resolve_manifest_path,
    safe_manifest_relative_path,
    venv_python_path,
)


SOURCE_REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_RUNTIME_DATA_DIR = SOURCE_REPO_ROOT / "artifacts" / "tmp" / "web_mvp_data"
DEFAULT_WEB_QUALITY_DATA_DIR = SOURCE_REPO_ROOT / "data" / "local_runtime" / "web-quality"
DEFAULT_WEB_MODEL_ROOT = SOURCE_REPO_ROOT / "data" / "local_runtime" / "web-models"


def resolve_data_root(default: Path = DEFAULT_RUNTIME_DATA_DIR, *, environ: Mapping[str, str] | None = None) -> Path:
    """Preserve the backend's explicit data directory, including relative paths."""
    env = os.environ if environ is None else environ
    configured = env.get("MEETING_COPILOT_DATA_DIR")
    return Path(configured).expanduser() if configured else default


def resolve_model_root(path: str | Path = DEFAULT_WEB_MODEL_ROOT) -> Path:
    """Resolve the source launcher's explicitly selected model collection."""
    return Path(path).expanduser().resolve()


def resolve_component_path(
    environ: Mapping[str, str],
    manifest: RuntimeManifest,
    env_name: str,
    default: Path,
    *,
    component_name: str,
    expected_kind: str,
    mirrored_fields: Sequence[Sequence[str]],
    preserve_symlink: bool = False,
) -> RuntimePathResolution:
    """Honor explicit paths, then a sealed manifest, then source-tree defaults."""
    configured = str(environ.get(env_name) or "").strip()
    if configured:
        path = Path(configured).expanduser()
        resolved = Path(os.path.abspath(path)) if preserve_symlink else path.resolve(strict=False)
        return RuntimePathResolution(resolved, "environment")
    if not manifest.configured:
        return RuntimePathResolution(default, "source")
    return resolve_manifest_component(
        manifest,
        component_name=component_name,
        expected_kind=expected_kind,
        mirrored_fields=mirrored_fields,
    )


ASR_RUNTIME_DIR = SOURCE_REPO_ROOT / "code" / "asr_runtime"
DEFAULT_SHERPA_MODEL = ASR_RUNTIME_DIR / "models" / "sherpa-onnx"
ONLINE_MODEL_NAME = "speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online"


def sherpa_xasr_paths() -> tuple[Path, Path, Path]:
    """Explicit source installation, independent of evaluation artifacts."""
    return (
        configured_local_path("MEETING_COPILOT_SHERPA_PYTHON", venv_python_path(ASR_RUNTIME_DIR / ".venv-sherpa")),
        ASR_RUNTIME_DIR / "scripts" / "sherpa_onnx_stream_worker.py",
        configured_local_path("MEETING_COPILOT_SHERPA_MODEL_DIR", DEFAULT_WEB_MODEL_ROOT / "sherpa-xasr-960"),
    )


def source_online_model() -> Path:
    return Path.home() / ".cache" / "modelscope" / "hub" / "models" / "iic" / ONLINE_MODEL_NAME


def configured_local_path(env_name: str, default: Path) -> Path:
    """Capture the source default at importer startup, without resolving symlinks."""
    configured = os.environ.get(env_name, "").strip()
    return Path(configured).expanduser() if configured else default


def workbench_data_root(path: Path, repo_root: Path) -> Path:
    """Workbench relative arguments have always been anchored at the checkout."""
    return (path if path.is_absolute() else repo_root / path).resolve()


def staged_model_root(repo_root: Path) -> Path:
    return repo_root / "artifacts" / "tmp" / "asr_chinese_repair" / "models"


@dataclass(frozen=True)
class ModelDirectories:
    online: Path
    offline: Path
    vad: Path
    punc: Path
    camplus: Path


def model_directories(root: Path) -> ModelDirectories:
    """Expand the launcher's chosen root. Do not canonicalize a second time."""
    return ModelDirectories(
        online=root / "online",
        offline=root / "offline",
        vad=root / "vad",
        punc=root / "punc",
        camplus=root / "camplus",
    )


# ModelScope keeps downloaded models below ``<cache>/hub/models/iic`` by
# default.  The managed development launcher used to look only under an
# untracked ``artifacts/tmp/asr_chinese_repair`` directory, so a valid local
# cache was silently omitted from the child environment.  Keep this fallback
# deterministic: only these exact model IDs and their protocol-required files
# are accepted, and a configured runtime manifest remains authoritative.
MODELSCOPE_CACHE_ENV_KEYS = ("MODELSCOPE_CACHE", "MODELSCOPE_HOME")
LOCAL_FILE_ASR_MODEL_CACHE_ENV = "MEETING_COPILOT_FILE_ASR_MODEL_CACHE_ROOT"
FILE_ASR_MODEL_CACHE_LAYOUT = {
    "offline": "speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
    "vad": "speech_fsmn_vad_zh-cn-16k-common-pytorch",
    "punc": "punc_ct-transformer_cn-en-common-vocab471067-large",
}
FILE_ASR_REQUIRED_MODEL_FILES = ("model.pt", "config.yaml")


def _complete_file_asr_model(path: Path) -> bool:
    """Return whether one cached FunASR model has the required entry files."""

    return path.is_dir() and all((path / filename).is_file() for filename in FILE_ASR_REQUIRED_MODEL_FILES)


def _modelscope_file_asr_cache_candidates(
    environ: Mapping[str, str] | None = None,
) -> list[Path]:
    """Build deterministic ModelScope cache roots without scanning the home dir."""

    effective_env = os.environ if environ is None else environ
    candidates: list[Path] = []
    explicit_cache_configured = bool(
        str(effective_env.get(LOCAL_FILE_ASR_MODEL_CACHE_ENV) or "").strip()
        or any(str(effective_env.get(name) or "").strip() for name in MODELSCOPE_CACHE_ENV_KEYS)
    )

    def add(value: str | Path | None) -> None:
        if value is None:
            return
        raw = str(value).strip()
        if not raw:
            return
        path = Path(raw).expanduser().resolve(strict=False)
        if path not in candidates:
            candidates.append(path)

    configured_root = effective_env.get(LOCAL_FILE_ASR_MODEL_CACHE_ENV)
    add(configured_root)
    for name in MODELSCOPE_CACHE_ENV_KEYS:
        raw = effective_env.get(name)
        if not str(raw or "").strip():
            continue
        root = Path(str(raw)).expanduser()
        add(root / "hub" / "models" / "iic")
        add(root / "models" / "iic")
        # This also supports callers that set MODELSCOPE_CACHE directly to the
        # final ``.../models/iic`` directory.
        add(root)

    if not explicit_cache_configured:
        add(Path.home() / ".cache" / "modelscope" / "hub" / "models" / "iic")
    return candidates


def discover_cached_file_asr_models(
    environ: Mapping[str, str] | None = None,
) -> dict[str, Path] | None:
    """Find a complete local file-ASR model set for managed development runs.

    This deliberately does not consult a host cache when a runtime manifest is
    configured. Packaged/sealed runtimes must use the paths and inventory in
    that manifest; falling back to arbitrary user-cache bytes would undermine
    relocation and provenance checks.
    """

    effective_env = os.environ if environ is None else environ
    if str(effective_env.get("MEETING_COPILOT_RUNTIME_MANIFEST") or "").strip():
        return None
    for cache_root in _modelscope_file_asr_cache_candidates(effective_env):
        models = {name: cache_root / directory for name, directory in FILE_ASR_MODEL_CACHE_LAYOUT.items()}
        if all(_complete_file_asr_model(path) for path in models.values()):
            return models
    return None


__all__ = [
    "ASR_RUNTIME_DIR",
    "DEFAULT_SHERPA_MODEL",
    "ONLINE_MODEL_NAME",
    "source_online_model",
    "configured_local_path",
    "workbench_data_root",
    "staged_model_root",
    "ModelDirectories",
    "model_directories",
    "MODELSCOPE_CACHE_ENV_KEYS",
    "LOCAL_FILE_ASR_MODEL_CACHE_ENV",
    "FILE_ASR_MODEL_CACHE_LAYOUT",
    "FILE_ASR_REQUIRED_MODEL_FILES",
    "discover_cached_file_asr_models",
    "COMPONENT_INVENTORY_SCHEMA",
    "RUNTIME_MANIFEST_ENV",
    "RUNTIME_MANIFEST_SCHEMA",
    "DEFAULT_RUNTIME_DATA_DIR",
    "DEFAULT_WEB_MODEL_ROOT",
    "DEFAULT_WEB_QUALITY_DATA_DIR",
    "SOURCE_REPO_ROOT",
    "RuntimeEnvironmentResolution",
    "RuntimeManifest",
    "RuntimePathResolution",
    "manifest_value",
    "packaged_funasr_environment",
    "read_runtime_manifest",
    "resolve_component_path",
    "resolve_data_root",
    "resolve_manifest_component",
    "resolve_manifest_path",
    "resolve_model_root",
    "safe_manifest_relative_path",
    "venv_python_path",
]
