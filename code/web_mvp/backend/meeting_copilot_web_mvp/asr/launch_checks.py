"""Fast path for opening a workbench before any voice engine is requested."""
from __future__ import annotations

import os
from pathlib import Path

from ..runtime_paths import SHERPA_MODEL_FOLDER, profile_model_path, venv_python_path
from .model_verification import SHERPA_XASR_FILES, verify_model


def apply_daily_defaults(env: dict[str, str], profile: str) -> None:
    """Pi remains available for an explicit opt-in via the in-app settings."""
    if profile == "live":
        return
    env["MEETING_COPILOT_REALTIME_REFINER_POLICY"] = os.environ.get(
        "MEETING_COPILOT_REALTIME_REFINER_POLICY", "on_demand"
    )
    env["MEETING_COPILOT_PI_BRIDGE_PREWARM"] = os.environ.get("MEETING_COPILOT_PI_BRIDGE_PREWARM", "0")
    if "MEETING_COPILOT_REALTIME_COACH_ENABLED" in os.environ:
        env["MEETING_COPILOT_REALTIME_COACH_ENABLED"] = os.environ["MEETING_COPILOT_REALTIME_COACH_ENABLED"]
    else:
        env.pop("MEETING_COPILOT_REALTIME_COACH_ENABLED", None)


def verify_profile(model_root: Path, data_dir: Path, specs: dict, *, full: bool) -> dict[str, list[str]]:
    files = {name: spec["files"] for name, spec in specs.items()}
    files[SHERPA_MODEL_FOLDER] = SHERPA_XASR_FILES
    return {
        name: verify_model(profile_model_path(model_root, data_dir, name), required, data_dir,
                           force=full, defer_new=not full)
        for name, required in files.items()
    }


def startup_report(root: Path, model_root: Path, data_dir: Path, specs: dict) -> dict:
    """Model failures must not prevent browsing history or changing engines."""
    backend = venv_python_path(root / "code/web_mvp/backend/.venv")
    frontend = root / "code/web_mvp/frontend_v2/dist/index.html"
    checks = [
        {"name": "frontend", "ok": frontend.is_file(), "detail": "npm ci && npm run build"},
        {"name": "backend", "ok": backend.is_file(), "detail": "backend Python environment"},
    ]
    results = verify_profile(model_root, data_dir, specs, full=False)
    return {
        "ready": all(item["ok"] for item in checks), "checks": checks,
        "models": results, "model_root": str(model_root), "data_dir": str(data_dir),
        "scope": "启动仅检查工作台。未验证的引擎在首次准备时校验，完整检查请运行 doctor。",
    }
