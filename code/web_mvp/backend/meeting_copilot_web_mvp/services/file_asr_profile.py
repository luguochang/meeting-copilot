"""Per-workbench file ASR selection and format diagnostics."""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ..asr.engine_registry import legacy_funasr_visible
from ..runtime_paths import SHERPA_MODEL_ENV
from . import sherpa_batch_transcribe as sherpa
from .batch_runtime import (
    _COMPONENT_ENV, _MODEL_COMPONENTS, _SUPPORTED_IMPORT_EXTENSIONS, _component_status,
)

@dataclass
class Selection:
    data_dir: Path | None
    provider: str = "local_funasr_batch"


# asyncio.to_thread propagates this scope. Separate app instances and imports
# never mutate a process-wide path or read another workbench's runtime_config.
_workspace: ContextVar[Selection | None] = ContextVar("file_asr_workspace", default=None)


@contextmanager
def workspace(data_dir: Path | None):
    selection = Selection(data_dir)
    token = _workspace.set(selection)
    try:
        yield selection
    finally:
        _workspace.reset(token)


def current_workspace() -> Path | None:
    scope = _workspace.get()
    return scope.data_dir if scope is not None else None


def _legacy_status(components, manifest_errors):
    invalid_components = [name for name, item in components.items() if item["status"] == "invalid"]
    missing_components = [
        name for name in (*_COMPONENT_ENV.keys(),) if components[name]["status"] != "ready"
    ]
    model_missing = [name for name in _MODEL_COMPONENTS if components[name]["status"] != "ready"]
    runtime_missing = [
        name for name in ("funasr_python", "worker") if components[name]["status"] != "ready"
    ]
    if manifest_errors or invalid_components:
        status = "invalid_runtime_configuration"
    elif runtime_missing:
        status = "file_asr_runtime_not_installed"
    elif model_missing:
        status = "file_asr_models_not_installed"
    else:
        status = "ready"
    return status, missing_components, invalid_components


def _formats(file_asr_available, missing_components, ffmpeg_path):
    format_capabilities: dict[str, dict[str, Any]] = {}
    for extension in _SUPPORTED_IMPORT_EXTENSIONS:
        converter_required = extension != ".wav"
        available = file_asr_available and (not converter_required or ffmpeg_path is not None)
        format_capabilities[extension.lstrip(".")] = {
            "available": available,
            "converter_required": converter_required,
            "missing_components": [
                *missing_components,
                *(["ffmpeg"] if converter_required and ffmpeg_path is None else []),
            ],
        }
    return format_capabilities


def _converter(runtime, components, environ, resolve):
    packaged_mode = runtime["packaged_mode"]
    ffmpeg_path: str | None
    converter_status = components["converter"]
    if packaged_mode:
        ffmpeg_path = resolve(
            packaged_mode=True,
            bundle_root=runtime["bundle_root"],
            sealed_path=runtime["components"]["converter"]["path"]
            if converter_status["status"] == "ready"
            else None,
        )
    elif environ is not None and environ is not os.environ:
        converter_path = runtime["components"]["converter"]["path"]
        ffmpeg_path = str(converter_path) if converter_status["status"] == "ready" else None
    else:
        ffmpeg_path = resolve(packaged_mode=False)
    return ffmpeg_path


def _standalone_legacy_inventory(environ, packaged_mode):
    """An isolated CLI inventory must not inherit a developer machine's default model."""
    if current_workspace():
        return False
    env = os.environ if environ is None else environ
    paths = (SHERPA_MODEL_ENV, "MEETING_COPILOT_RUNTIME_CONFIG", "MEETING_COPILOT_DATA_DIR")
    if any(env.get(key) for key in paths):
        return False
    if environ is not None and environ is not os.environ:
        return packaged_mode or any(key in env for key in _COMPONENT_ENV.values())
    return packaged_mode and all(env.get(key) for key in _COMPONENT_ENV.values())


def describe(runtime: dict, environ: Mapping[str, str] | None, resolve_ffmpeg) -> dict[str, Any]:
    env = os.environ if environ is None else environ
    components = {
        name: _component_status(name, component)
        for name, component in runtime["components"].items()
    }
    manifest_errors = list(runtime["manifest_errors"])
    packaged_mode = runtime["packaged_mode"]
    converter_status = components["converter"]
    ffmpeg_path = _converter(runtime, components, environ, resolve_ffmpeg)
    status, missing_components, invalid_components = _legacy_status(components, manifest_errors)
    legacy = legacy_funasr_visible(env)
    legacy_inventory = _standalone_legacy_inventory(environ, packaged_mode)
    selected = not legacy_inventory and not (legacy and status == "ready")
    if selected:
        light = sherpa.availability(current_workspace(), env)
        if light == "ready" or (not legacy and (not packaged_mode or current_workspace() or status != "ready")):
            status = light
            missing_components = [] if light == "ready" else ["sherpa_xasr_960"]
            invalid_components = ["sherpa_xasr_960"] if light == "sherpa_model_invalid" else []
            components = {"sherpa_xasr_960": {"status": status, "source": "local"}}
        else:
            selected = False
    provider = sherpa.PROVIDER if selected else "local_funasr_batch"
    scope = _workspace.get()
    if scope is not None:
        scope.provider = provider
    file_asr_available = status == "ready"
    format_capabilities = _formats(file_asr_available, missing_components, ffmpeg_path)
    return {
        "schema_version": "meeting_copilot.file_asr_capability.v1",
        "status": status,
        "provider": provider,
        "available": file_asr_available,
        "configuration_source": runtime["source"],
        "manifest_status": "invalid" if manifest_errors else "loaded" if runtime["manifest_path"] else "not_configured",
        "components": {
            name: item for name, item in components.items() if name != "converter"
        }
        | {
            "ffmpeg": {
                "status": "ready" if ffmpeg_path else "missing",
                "source": "bundled" if packaged_mode and ffmpeg_path else "environment_or_system" if ffmpeg_path else "unavailable",
                "reason": None if ffmpeg_path else converter_status["reason"] or "path_missing",
                "missing_required_files": [],
            }
        },
        "missing_components": missing_components,
        "invalid_components": invalid_components,
        "manifest_errors": manifest_errors,
        "model_package": {} if selected else runtime["model_package"],
        "supported_import_formats": list(_SUPPORTED_IMPORT_EXTENSIONS),
        "formats": format_capabilities,
        "network_offline": None,
        "remote_asr_used": False,
        "model_download_performed": False,
    }
