"""FunASR worker configuration for source and sealed installations."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Mapping

from ..runtime_paths import (
    ASR_RUNTIME_DIR,
    DEFAULT_SHERPA_MODEL,
    source_online_model,
    configured_local_path as _configured_local_path,
    RuntimeManifest,
    manifest_value,
    packaged_funasr_environment,
    read_runtime_manifest,
    resolve_component_path,
    venv_python_path,
)
from ..transcript_normalizer import hotwords as _hotwords
from .constants import _log


_SHERPA_VENV_PY = venv_python_path(ASR_RUNTIME_DIR / ".venv-sherpa")
_SHERPA_WORKER = ASR_RUNTIME_DIR / "scripts" / "sherpa_stream_worker.py"
_SHERPA_MODEL = DEFAULT_SHERPA_MODEL


@dataclass(frozen=True)
class _FunasrRuntimeConfig:
    python: Path | None
    worker: Path | None
    model: Path | None
    engine: str
    manifest: RuntimeManifest
    errors: tuple[str, ...] = ()


def _declared_engine(environ: Mapping[str, str], manifest: RuntimeManifest, errors: list[str]) -> str:
    configured_engine = str(environ.get("MEETING_COPILOT_FUNASR_ENGINE") or "").strip().lower()
    if configured_engine:
        engine = configured_engine
    elif manifest.configured:
        declared_engines = {
            str(manifest_value(manifest.payload, "realtime_model", "engine") or "").strip().lower(),
            str(manifest_value(manifest.payload, "realtime_runtime", "engine") or "").strip().lower(),
        }
        declared_engines.discard("")
        if len(declared_engines) == 1:
            engine = next(iter(declared_engines))
        else:
            engine = "pytorch"
            errors.append("realtime_engine_manifest_mismatch")
    else:
        engine = _FUNASR_ENGINE
    if engine not in {"pytorch", "onnx"}:
        errors.append("realtime_engine_invalid")
        engine = "pytorch"
    return engine


def _resolve_funasr_runtime(
    environ: Mapping[str, str] | None = None,
) -> _FunasrRuntimeConfig:
    effective_env = os.environ if environ is None else environ
    manifest = read_runtime_manifest(effective_env)
    errors: list[str] = list(manifest.errors)
    component_path = partial(resolve_component_path, effective_env, manifest)

    python = component_path(
        "MEETING_COPILOT_FUNASR_PYTHON",
        _FUNASR_VENV_PY,
        component_name="file_asr.python_launcher",
        expected_kind="file",
        mirrored_fields=(
            ("runtimes", "funasr", "venv_executable"),
            ("file_asr", "runtime", "executable"),
        ),
        preserve_symlink=True,
    )
    worker = component_path(
        "MEETING_COPILOT_FUNASR_WORKER",
        _FUNASR_WORKER,
        component_name="realtime_asr.worker",
        expected_kind="file",
        mirrored_fields=(
            ("workers", "realtime"),
            ("worker_inventory", "realtime", "path"),
        ),
    )
    model = component_path(
        "MEETING_COPILOT_FUNASR_MODEL_DIR",
        _FUNASR_MODEL_DIR,
        component_name="realtime_asr.model",
        expected_kind="directory",
        mirrored_fields=(("realtime_model", "root"),),
    )
    for resolved in (python, worker, model):
        errors.extend(error for error in resolved.errors if error not in errors)
    engine = _declared_engine(effective_env, manifest, errors)
    return _FunasrRuntimeConfig(
        python=python.path,
        worker=worker.path,
        model=model.path,
        engine=engine,
        manifest=manifest,
        errors=tuple(dict.fromkeys(errors)),
    )


def _funasr_process_environment(
    runtime: _FunasrRuntimeConfig | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Use the bundled FunASR runtime instead of the backend's Python home."""
    effective_env = os.environ if environ is None else environ
    runtime = runtime or _resolve_funasr_runtime(effective_env)
    environment = dict(effective_env)
    for key in list(environment):
        upper = key.upper()
        if upper.endswith("_API_KEY") or upper in {
            "AUTHORIZATION",
            "MEETING_COPILOT_LOCAL_API_TOKEN",
        }:
            environment.pop(key, None)
    environment.pop("PYTHONHOME", None)
    environment.pop("PYTHONPATH", None)
    python_home = str(effective_env.get("MEETING_COPILOT_FUNASR_PYTHON_HOME") or "").strip()
    python_path = str(effective_env.get("MEETING_COPILOT_FUNASR_PYTHONPATH") or "").strip()
    site_packages = str(effective_env.get("MEETING_COPILOT_FUNASR_SITE_PACKAGES") or "").strip()
    packaged_environment = packaged_funasr_environment(
        runtime.manifest,
        worker_path=runtime.worker,
        include_realtime_runtime=runtime.engine == "onnx",
    )
    if packaged_environment.errors:
        _log.warning(
            "asr.sidecar.funasr.packaged_environment_invalid",
            errors=list(packaged_environment.errors),
        )
    else:
        python_home = python_home or packaged_environment.values.get("PYTHONHOME", "")
        python_path = python_path or packaged_environment.values.get("PYTHONPATH", "")
        site_packages = site_packages or packaged_environment.values.get("MEETING_COPILOT_FUNASR_SITE_PACKAGES", "")
    if python_home:
        environment["PYTHONHOME"] = python_home
    if python_path:
        environment["PYTHONPATH"] = python_path
    if site_packages:
        environment["MEETING_COPILOT_FUNASR_SITE_PACKAGES"] = site_packages
    # The resident JSONL protocol is UTF-8. Windows otherwise inherits the
    # active ANSI code page for redirected stdout and corrupts Chinese text.
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["MODELSCOPE_OFFLINE"] = "1"
    environment["HF_HUB_OFFLINE"] = "1"
    environment["TRANSFORMERS_OFFLINE"] = "1"
    return environment


_FUNASR_VENV_PY = _configured_local_path(
    "MEETING_COPILOT_FUNASR_PYTHON",
    venv_python_path(ASR_RUNTIME_DIR / ".venv-funasr"),
)
_FUNASR_WORKER = _configured_local_path(
    "MEETING_COPILOT_FUNASR_WORKER",
    ASR_RUNTIME_DIR / "scripts" / "funasr_stream_worker.py",
)
_FUNASR_MODEL_DIR = _configured_local_path(
    "MEETING_COPILOT_FUNASR_MODEL_DIR",
    source_online_model(),
)
_FUNASR_ENGINE = os.environ.get("MEETING_COPILOT_FUNASR_ENGINE", "pytorch").strip().lower()
if _FUNASR_ENGINE not in {"pytorch", "onnx"}:
    _FUNASR_ENGINE = "pytorch"
# The streaming model owns replaceable preview text only. A 960 ms stride leaves
# room for CPU inference and transport inside the 1.2 s visible-preview target,
# while increasing inference frequency by only 25% over the stable 1.2 s
# profile. The independent offline refiner still owns every authoritative final
# and therefore the quality/accuracy contract.
FUNASR_REALTIME_PROFILE = "responsive_preview_authoritative_refiner"
FUNASR_REALTIME_CHUNK_SIZE = [0, 16, 8]
FUNASR_REALTIME_ENCODER_CHUNK_LOOK_BACK = 4
FUNASR_REALTIME_DECODER_CHUNK_LOOK_BACK = 1


def _funasr_worker_command(
    venv_python: Path | None = None,
    *,
    session_hotword_values: tuple[str, ...] = (),
    runtime: _FunasrRuntimeConfig | None = None,
) -> list[str]:
    runtime = runtime or _resolve_funasr_runtime()
    command = [
        str(venv_python or runtime.python),
        str(runtime.worker),
        "--model",
        str(runtime.model),
        "--engine",
        runtime.engine,
        "--chunk-size",
        ",".join(str(value) for value in FUNASR_REALTIME_CHUNK_SIZE),
        "--encoder-chunk-look-back",
        str(FUNASR_REALTIME_ENCODER_CHUNK_LOOK_BACK),
        "--decoder-chunk-look-back",
        str(FUNASR_REALTIME_DECODER_CHUNK_LOOK_BACK),
    ]
    try:
        hotwords = list(
            dict.fromkeys(
                [
                    *[str(value).strip() for value in _hotwords() if str(value).strip()],
                    *session_hotword_values,
                ]
            )
        )
        if hotwords:
            command += ["--hotwords", " ".join(hotwords)]
    except Exception:
        pass
    return command
