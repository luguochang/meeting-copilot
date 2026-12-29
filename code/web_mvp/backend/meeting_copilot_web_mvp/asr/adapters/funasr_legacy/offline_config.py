from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from meeting_copilot_web_mvp.local_runtime_paths import (
    packaged_funasr_environment,
    read_runtime_manifest,
    resolve_manifest_component,
)

from ....runtime_paths import ASR_RUNTIME_DIR

_FILE_CHUNK_MIN_SAMPLES = 20 * 16_000
_FILE_CHUNK_MAX_SAMPLES = 30 * 16_000
_FILE_CHUNK_SEARCH_STEP_SAMPLES = 1_600
_FILE_CHUNK_ENERGY_WINDOW_SAMPLES = 3_200
DEFAULT_REFINER_IDLE_UNLOAD_SECONDS = 120.0
REALTIME_REFINER_POLICY_ENV = "MEETING_COPILOT_REALTIME_REFINER_POLICY"
DEFAULT_REALTIME_REFINER_POLICY = "online_only"
REALTIME_REFINER_POLICY_MODES = frozenset({"online_only", "on_demand", "prewarm"})
ONLINE_ONLY_REFINEMENT_REASON = "offline_refinement_bypassed_by_resource_policy"
RESOURCE_GUARD_ONLINE_FINAL_REASON = "offline_refinement_resource_guard_online_final"
WARMING_REFINEMENT_REASON = "offline_worker_warming_up"
BACKGROUND_REFINEMENT_WARMING_REASON = "offline_refinement_warming"
WARMING_ONLINE_FINAL_REASON = "offline_refinement_warming_online_final"
ONLINE_FINAL_RESOURCE_GUARD_ERRORS = frozenset({
    "asr_capacity_unavailable", "asr_resource_guard_triggered", "asr_cold_start_busy",
})
_STARTUP_EXCEPTION_CODES = {
    "FileNotFoundError": "worker_model_file_missing",
    "PermissionError": "worker_model_file_unreadable",
    "UnpicklingError": "worker_checkpoint_load_failed",
    "ValueError": "worker_model_load_failed",
    "TypeError": "worker_model_load_failed",
    "AssertionError": "worker_model_load_failed",
    "KeyError": "worker_model_load_failed",
    "AttributeError": "worker_model_load_failed",
    "RuntimeError": "worker_model_load_failed",
    "ModuleNotFoundError": "worker_dependency_unavailable",
    "ImportError": "worker_dependency_unavailable",
    "OSError": "worker_model_load_failed",
}
_CHECKPOINT_MODEL_NAMES = frozenset({"SeacoParaformer", "CTTransformer", "FsmnVADStreaming"})


def _startup_exception_name(line: str) -> str | None:
    match = re.match(r"^(?:[A-Za-z_][A-Za-z0-9_]*\.)*([A-Za-z_][A-Za-z0-9_]{0,60})\s*:", line.strip())
    name = match.group(1) if match else None
    return name if name in _STARTUP_EXCEPTION_CODES else None


@dataclass(frozen=True)
class RefinementResult:
    text: str
    status: str
    model_id: str | None = None
    reason: str | None = None

    @property
    def authoritative(self) -> bool:
        return self.status == "refined" and bool(self.text.strip())


def realtime_refiner_policy(
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Resolve the realtime-only resource policy without changing file ASR."""

    effective_env = os.environ if environ is None else environ
    configured_value = str(effective_env.get(REALTIME_REFINER_POLICY_ENV) or "").strip()
    normalized = configured_value.casefold().replace("-", "_")
    if not normalized:
        mode = DEFAULT_REALTIME_REFINER_POLICY
        source = "default_resource_guard"
        warning = None
    elif normalized in REALTIME_REFINER_POLICY_MODES:
        mode = normalized
        source = "environment"
        warning = (
            "offline_refiner_cold_start_deferred_to_first_final"
            if mode == "on_demand"
            else None
        )
    else:
        mode = DEFAULT_REALTIME_REFINER_POLICY
        source = "invalid_environment_fallback"
        warning = "invalid_realtime_refiner_policy_fell_back_to_online_only"
    return {
        "schema_version": "realtime_refiner_policy.v1",
        "mode": mode,
        "source": source,
        "environment_variable": REALTIME_REFINER_POLICY_ENV,
        "configured_value": configured_value or None,
        "realtime_refinement_enabled": mode != "online_only",
        "prewarm_enabled": mode == "prewarm",
        "cold_start_deferred": mode == "on_demand",
        "degradation_reason": (
            ONLINE_ONLY_REFINEMENT_REASON if mode == "online_only" else None
        ),
        "warning": warning,
    }


def _path_env(
    *names: str,
    environ: Mapping[str, str] | None = None,
    preserve_symlink: bool = False,
) -> Path | None:
    effective_env = os.environ if environ is None else environ
    for name in names:
        value = str(effective_env.get(name) or "").strip()
        if value:
            path = Path(value).expanduser()
            if preserve_symlink:
                return Path(os.path.abspath(path))
            return path.resolve(strict=False)
    return None


def _refiner_components(component):
    python = component(
        ("MEETING_COPILOT_REALTIME_REFINER_PYTHON", "MEETING_COPILOT_BATCH_FUNASR_PYTHON"),
        component_name="file_asr.python_launcher",
        expected_kind="file",
        mirrored_fields=(
            ("runtimes", "funasr", "venv_executable"),
            ("file_asr", "runtime", "executable"),
        ),
        preserve_symlink=True,
    )
    worker = component(
        ("MEETING_COPILOT_REALTIME_REFINER_WORKER",),
        component_name="realtime_asr.offline_refiner_worker",
        expected_kind="file",
        mirrored_fields=(("offline_refiner", "worker", "path"),),
        default=ASR_RUNTIME_DIR / "scripts"
        / "funasr_offline_refiner_worker.py",
    )
    model = component(
        ("MEETING_COPILOT_REALTIME_REFINER_MODEL", "MEETING_COPILOT_FILE_ASR_MODEL_DIR"),
        component_name="file_asr.model.offline",
        expected_kind="directory",
        mirrored_fields=(
            ("offline_refiner", "models", "offline"),
            ("file_asr", "models", "offline", "root"),
        ),
    )
    vad = component(
        ("MEETING_COPILOT_REALTIME_REFINER_VAD_MODEL", "MEETING_COPILOT_FILE_ASR_VAD_MODEL_DIR"),
        component_name="file_asr.model.vad",
        expected_kind="directory",
        mirrored_fields=(
            ("offline_refiner", "models", "vad"),
            ("file_asr", "models", "vad", "root"),
        ),
    )
    punc = component(
        ("MEETING_COPILOT_REALTIME_REFINER_PUNC_MODEL", "MEETING_COPILOT_FILE_ASR_PUNC_MODEL_DIR"),
        component_name="file_asr.model.punc",
        expected_kind="directory",
        mirrored_fields=(
            ("offline_refiner", "models", "punc"),
            ("file_asr", "models", "punc", "root"),
        ),
    )
    return python, worker, model, vad, punc

def _configured_components(
    environ: Mapping[str, str] | None = None,
) -> tuple[Path | None, Path | None, Path | None, Path | None, Path | None]:
    effective_env = os.environ if environ is None else environ
    manifest = read_runtime_manifest(effective_env)

    def component(
        env_names: tuple[str, ...],
        *,
        component_name: str,
        expected_kind: str,
        mirrored_fields: tuple[tuple[str, ...], ...],
        default: Path | None = None,
        preserve_symlink: bool = False,
    ) -> Path | None:
        configured = _path_env(
            *env_names,
            environ=effective_env,
            preserve_symlink=preserve_symlink,
        )
        if configured is not None:
            return configured
        if not manifest.configured:
            return default
        return resolve_manifest_component(
            manifest,
            component_name=component_name,
            expected_kind=expected_kind,
            mirrored_fields=mirrored_fields,
        ).path

    return _refiner_components(component)


def _component_missing(name: str, path: Path | None) -> bool:
    if path is None:
        return True
    if name in {"python", "worker"}:
        return not path.is_file()
    return not path.is_dir() or not (path / "model.pt").is_file() or not (path / "config.yaml").is_file()


def refinement_capability() -> dict[str, Any]:
    policy = realtime_refiner_policy()
    python, worker, model, vad, punc = _configured_components()
    missing = [
        name
        for name, path in (
            ("python", python),
            ("worker", worker),
            ("offline_model", model),
            ("vad_model", vad),
            ("punc_model", punc),
        )
        if _component_missing(name, path)
    ]
    return {
        "status": "ready" if not missing else "unavailable",
        "missing_components": missing,
        "model_id": model.name if model is not None else None,
        "process_resident": True,
        "remote_asr_used": False,
        "model_download_performed": False,
        "realtime_policy": policy,
    }


def _offline_environment(
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    effective_env = os.environ if environ is None else environ
    env = dict(effective_env)
    for key in list(env):
        upper = key.upper()
        if upper.endswith("_API_KEY") or upper in {
            "AUTHORIZATION",
            "MEETING_COPILOT_LOCAL_API_TOKEN",
        }:
            env.pop(key, None)
    python_home = str(
        effective_env.get("MEETING_COPILOT_REALTIME_REFINER_PYTHON_HOME") or ""
    ).strip()
    python_path = str(
        effective_env.get("MEETING_COPILOT_REALTIME_REFINER_PYTHONPATH") or ""
    ).strip()
    site_packages = str(effective_env.get("MEETING_COPILOT_FUNASR_SITE_PACKAGES") or "").strip()
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    manifest = read_runtime_manifest(effective_env)
    worker = _configured_components(effective_env)[1]
    packaged_environment = packaged_funasr_environment(
        manifest,
        worker_path=worker,
        include_realtime_runtime=False,
    )
    if not packaged_environment.errors:
        python_home = python_home or packaged_environment.values.get("PYTHONHOME", "")
        python_path = python_path or packaged_environment.values.get("PYTHONPATH", "")
        site_packages = site_packages or packaged_environment.values.get(
            "MEETING_COPILOT_FUNASR_SITE_PACKAGES", ""
        )
    if python_home:
        env["PYTHONHOME"] = python_home
    if python_path:
        env["PYTHONPATH"] = python_path
    if site_packages:
        env["MEETING_COPILOT_FUNASR_SITE_PACKAGES"] = site_packages
    env.update({
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "MODELSCOPE_OFFLINE": "1",
        "HF_HUB_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
    })
    return env


def _worker_failure_code(line: str, *, startup: bool = False) -> str | None:
    """Classify diagnostics without retaining provider logs, paths or transcript text."""
    lowered = line.casefold()
    if any(value in lowered for value in ("not enough memory", "out of memory", "cannot allocate memory", "winerror 1455")):
        return "worker_out_of_memory"
    if "dll load failed" in lowered or "winerror 126" in lowered or "winerror 127" in lowered:
        return "worker_dependency_load_failed"
    if "modulenotfounderror" in lowered or "importerror" in lowered:
        return "worker_dependency_unavailable"
    if startup:
        return _STARTUP_EXCEPTION_CODES.get(_startup_exception_name(line))
    return None
