"""Small source-launch environment builder. No inference dependencies."""
from __future__ import annotations

import os
from pathlib import Path
import sys

from .. import runtime_paths
from .model_verification import FUNASR_ONLINE_FILES, SHERPA_XASR_FILES, verify_model


SECRET_PROVIDER_ENV_KEYS = {
    "LLM_GATEWAY_BASE_URL",
    "LLM_GATEWAY_API_KEY",
    "LLM_GATEWAY_MODEL",
    "LLM_GATEWAY_REALTIME_MODEL",
    "LLM_GATEWAY_CORRECTION_MODEL",
    "LLM_GATEWAY_API_STYLE",
    "LLM_GATEWAY_TIMEOUT_SECONDS",
    "LLM_GATEWAY_PROVIDER_LABEL",
    "LLM_GATEWAY_IS_MOCK",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
}
REALTIME_REFINER_POLICY_CHOICES = frozenset({"online_only", "on_demand", "prewarm"})
CORRECTION_PRICING_MODE_CHOICES = frozenset({"metered", "unmetered"})
REALTIME_COACH_CUTOFF_MIN_MS = 1_000
REALTIME_COACH_CUTOFF_MAX_MS = 10_000


def _source_defaults(env: dict[str, str], repo_root: Path, provider_mode: str) -> None:
    # Installed development ASR assets may live outside the historic staging
    # cache. Read only these non-secret local runtime defaults before capability
    # discovery; an explicit shell/deployment value always wins.
    local_runtime_keys = {
        "MEETING_COPILOT_REALTIME_REFINER_PYTHON", "MEETING_COPILOT_REALTIME_REFINER_WORKER",
        "MEETING_COPILOT_REALTIME_REFINER_MODEL", "MEETING_COPILOT_REALTIME_REFINER_VAD_MODEL",
        "MEETING_COPILOT_REALTIME_REFINER_PUNC_MODEL", "MEETING_COPILOT_BATCH_FUNASR_PYTHON",
        "MEETING_COPILOT_FILE_ASR_MODEL_DIR", "MEETING_COPILOT_FILE_ASR_VAD_MODEL_DIR",
        "MEETING_COPILOT_FILE_ASR_PUNC_MODEL_DIR",
        "MEETING_COPILOT_BATCH_TRANSCRIBE_WORKER", "MEETING_COPILOT_SOURCE_RUNTIME",
        "MEETING_COPILOT_FFMPEG",
    }
    try:
        from dotenv import dotenv_values
        path_defaults = dotenv_values(repo_root / ".env")
    except ImportError:
        path_defaults = {}
    for key in local_runtime_keys:
        if path_defaults.get(key):
            env.setdefault(key, str(path_defaults[key]))
    if provider_mode == "safe":
        for key in SECRET_PROVIDER_ENV_KEYS:
            env.pop(key, None)
    elif provider_mode != "inherit":
        raise ValueError("provider_mode must be safe or inherit")


def _provider_options(env, provider_mode, correction_pricing_mode, realtime_coach_cutoff_ms, realtime_refiner_policy):
    configured_pricing_mode = str(
        correction_pricing_mode or env.get("LLM_CORRECTION_PRICING_MODE") or ""
    ).strip().lower()
    if configured_pricing_mode and configured_pricing_mode not in CORRECTION_PRICING_MODE_CHOICES:
        raise ValueError("correction_pricing_mode must be metered or unmetered")
    if configured_pricing_mode:
        env["LLM_CORRECTION_PRICING_MODE"] = configured_pricing_mode

    configured_cutoff = realtime_coach_cutoff_ms
    if configured_cutoff is None:
        raw_cutoff = str(env.get("MEETING_COPILOT_REALTIME_READY_CUTOFF_MS") or "").strip()
        if raw_cutoff:
            try:
                configured_cutoff = int(raw_cutoff)
            except ValueError as exc:
                raise ValueError("realtime_coach_cutoff_ms must be an integer") from exc
    if configured_cutoff is not None:
        configured_cutoff = int(configured_cutoff)
        if not REALTIME_COACH_CUTOFF_MIN_MS <= configured_cutoff <= REALTIME_COACH_CUTOFF_MAX_MS:
            raise ValueError("realtime_coach_cutoff_ms must be between 1000 and 10000")
        env["MEETING_COPILOT_REALTIME_READY_CUTOFF_MS"] = str(configured_cutoff)

    configured_refiner_policy = str(
        realtime_refiner_policy or env.get("MEETING_COPILOT_REALTIME_REFINER_POLICY") or ""
    ).strip().lower().replace("-", "_")
    if configured_refiner_policy and configured_refiner_policy not in REALTIME_REFINER_POLICY_CHOICES:
        raise ValueError(
            "realtime_refiner_policy must be online_only, on_demand, or prewarm"
        )
    if configured_refiner_policy:
        env["MEETING_COPILOT_REALTIME_REFINER_POLICY"] = configured_refiner_policy
    elif provider_mode == "inherit":
        env["MEETING_COPILOT_REALTIME_REFINER_POLICY"] = "prewarm"

    if provider_mode == "inherit":
        env.setdefault("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "pi")
        env.setdefault("MEETING_COPILOT_PI_LOCAL_REFLEX_FIRST", "0")
        env.setdefault("MEETING_COPILOT_PI_BRIDGE_PREWARM", "1")


def _pythonpath(env, backend_root, core_root):
    existing_pythonpath = env.get("PYTHONPATH", "")
    pythonpath_parts = [str(backend_root), str(core_root)]
    if os.name == "nt":
        venv_site_packages = Path(sys.prefix) / "Lib" / "site-packages"
        if venv_site_packages.is_dir():
            pythonpath_parts.append(str(venv_site_packages))
    if existing_pythonpath:
        pythonpath_parts.append(existing_pythonpath)
    env["PYTHONPATH"] = os.pathsep.join(pythonpath_parts)


def _refiner_paths(env, repo_root, model_root):
    """Use deployed local models, or the existing complete ModelScope cache."""
    if env.get("MEETING_COPILOT_RUNTIME_MANIFEST"):
        return
    models = runtime_paths.model_directories(model_root)
    directories = {"offline": models.offline, "vad": models.vad, "punc": models.punc}
    if not all(path.is_dir() for path in directories.values()):
        directories = runtime_paths.discover_cached_file_asr_models(env)
        if directories is None:
            return
    runner = repo_root / "code/asr_runtime"
    interpreter = runtime_paths.venv_python_path(runner / ".venv-funasr")
    worker = runner / "scripts/funasr_offline_refiner_worker.py"
    if not interpreter.is_file() or not worker.is_file():
        return
    env.setdefault("MEETING_COPILOT_REALTIME_REFINER_PYTHON", str(interpreter))
    env.setdefault("MEETING_COPILOT_REALTIME_REFINER_WORKER", str(worker))
    env.setdefault("MEETING_COPILOT_REALTIME_REFINER_MODEL", str(directories["offline"]))
    env.setdefault("MEETING_COPILOT_REALTIME_REFINER_VAD_MODEL", str(directories["vad"]))
    env.setdefault("MEETING_COPILOT_REALTIME_REFINER_PUNC_MODEL", str(directories["punc"]))
    hotwords = repo_root / "configs/asr_hotwords.json"
    if hotwords.is_file():
        env.setdefault("MEETING_COPILOT_REALTIME_REFINER_HOTWORDS", str(hotwords))
    env.setdefault("MEETING_COPILOT_REALTIME_REFINER_PREWARM_TIMEOUT_SECONDS", "60")


def _legacy_preview(env, repo_root):
    """Preserve the historical acceptance helper, outside the daily launch path."""
    onnx_preview_root = repo_root / "artifacts" / "tmp" / "asr_preview_bakeoff"
    onnx_preview_model = onnx_preview_root / "onnx-online"
    onnx_preview_runtime = onnx_preview_root / "runtime"
    onnx_preview_ready = (
        (onnx_preview_model / "model.onnx").is_file()
        and (onnx_preview_model / "decoder.onnx").is_file()
        and (onnx_preview_model / "config.yaml").is_file()
        and (onnx_preview_model / "am.mvn").is_file()
        and (onnx_preview_model / "tokens.json").is_file()
        and (onnx_preview_runtime / "funasr_onnx").is_dir()
        and (onnx_preview_runtime / "onnxruntime").is_dir()
    )
    if onnx_preview_ready:
        env.setdefault("MEETING_COPILOT_FUNASR_ENGINE", "onnx")
        if env.get("MEETING_COPILOT_FUNASR_ENGINE", "").strip().lower() == "onnx":
            env.setdefault("MEETING_COPILOT_FUNASR_MODEL_DIR", str(onnx_preview_model))
            env.setdefault("MEETING_COPILOT_FUNASR_PYTHONPATH", str(onnx_preview_runtime))


def build_child_env(
    *, repo_root: Path, backend_root: Path, core_root: Path, data_dir: Path,
    provider_mode: str, realtime_refiner_policy: str | None, correction_pricing_mode: str | None,
    realtime_coach_cutoff_ms: int | None, managed: bool,
) -> dict[str, str]:
    env = dict(os.environ)
    _source_defaults(env, repo_root, provider_mode)
    _pythonpath(env, backend_root, core_root)
    env["MEETING_COPILOT_DATA_DIR"] = str(runtime_paths.workbench_data_root(data_dir, repo_root))
    if managed:
        env.setdefault("MEETING_COPILOT_REALTIME_REFINER_POLICY", "on_demand")
        env.setdefault("MEETING_COPILOT_PI_BRIDGE_PREWARM", "0")
        env.setdefault("MEETING_COPILOT_REALTIME_COACH_RUNTIME", "pi")
        standard = runtime_paths.DEFAULT_WEB_MODEL_ROOT
        if not env.get("MEETING_COPILOT_RUNTIME_MANIFEST"):
            env.setdefault("MEETING_COPILOT_SOURCE_RUNTIME", "1")
            env.setdefault("MEETING_COPILOT_FUNASR_MODEL_DIR", str(standard / "online"))
            env.setdefault("MEETING_COPILOT_FUNASR_ENGINE", "pytorch")
            runtime_paths.apply_sherpa_launch_default(env, standard)
        _refiner_paths(env, repo_root, standard)
    else:
        # External acceptance launchers may still request the older test layout.
        _refiner_paths(env, repo_root, runtime_paths.staged_model_root(repo_root))
        _legacy_preview(env, repo_root)
    _provider_options(env, provider_mode, correction_pricing_mode, realtime_coach_cutoff_ms, realtime_refiner_policy)
    return env


def inspect_models(env: dict[str, str], *, force: bool = False) -> dict[str, list[str]]:
    """Never mark a new installation verified from file existence alone."""
    if env.get("MEETING_COPILOT_RUNTIME_MANIFEST"):
        return {}  # A packaged runtime has its own component inventory and checks.
    sources = {
        "sherpa_xasr_960": ("MEETING_COPILOT_SHERPA_MODEL_DIR", SHERPA_XASR_FILES),
        "funasr_pytorch": ("MEETING_COPILOT_FUNASR_MODEL_DIR", FUNASR_ONLINE_FILES),
    }
    data = Path(env["MEETING_COPILOT_DATA_DIR"])
    return {
        name: verify_model(
            runtime_paths.sherpa_model_path(data, environ=env) if name == "sherpa_xasr_960" else Path(env[key]),
            files, data, force=force, defer_new=not force,
        )
        for name, (key, files) in sources.items()
    }
