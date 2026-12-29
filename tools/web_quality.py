#!/usr/bin/env python3
"""Prepare and launch the complete local web experience with explicit ASR paths.

Run with the backend Python environment. Model downloads use the separate
FunASR Python environment. No credentials or existing meeting settings are copied.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
# This script also runs directly, outside an installed backend package.
sys.path.insert(0, str(ROOT / "code" / "web_mvp" / "backend"))
try:
    from meeting_copilot_web_mvp import runtime_paths
    from meeting_copilot_web_mvp.services.copilot_settings import legacy_runtime
    from meeting_copilot_web_mvp.asr import launch_checks, model_verification
finally:
    sys.path.pop(0)


DEFAULT_MODELS = runtime_paths.DEFAULT_WEB_MODEL_ROOT
DEFAULT_DATA = runtime_paths.DEFAULT_WEB_QUALITY_DATA_DIR
ASR_ROOT = runtime_paths.ASR_RUNTIME_DIR
BRIDGE = ROOT / "code/agent_runtime/pi_coach_bridge"


def python_in(directory: Path) -> Path:
    return runtime_paths.venv_python_path(directory)


def model_specs() -> dict:
    packs = ASR_ROOT / "model_packs"
    file_pack = json.loads((packs / "file-asr-zh-cn-20260718.manifest.json").read_text())
    speaker_pack = json.loads((packs / "diarization-camplus-zh-cn.manifest.json").read_text())
    models = {
        "online": {
            "model_id": "iic/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online",
            "files": dict(model_verification.FUNASR_ONLINE_FILES),
        },
        **{name: file_pack["models"][name] for name in ("offline", "vad", "punc")},
        "camplus": {**speaker_pack["models"]["camplus"], "files": speaker_pack["models"]["camplus"]["required_files"]},
    }
    # Upstream 'master' is a download locator, never our version identity.
    # Every inference file must match the recorded SHA-256 after download.
    for name, spec in models.items():
        spec["revision"] = "v2.0.2" if name == "camplus" else "v2.0.4" if name == "vad" else "master"
    return models


sha256 = model_verification.sha256


def model_errors(directory: Path, spec: dict) -> list[str]:
    errors = []
    for name, expected in spec["files"].items():
        path = directory / name
        if not path.is_file():
            errors.append(f"missing:{name}")
        elif sha256(path) != expected:
            errors.append(f"sha256_mismatch:{name}")
    return errors


def selected_models(profile: str) -> dict:
    specs = model_specs()
    return {"online": specs["online"]} if profile == "live" else specs


def download_models(model_root: Path, cache_root: Path, profile: str = "full", local_only: bool = False) -> None:
    interpreter = python_in(ASR_ROOT / ".venv-funasr")
    for name, spec in selected_models(profile).items():
        target = model_root / name
        errors = model_errors(target, spec)
        if not errors:
            print(f"{name}: verified {target}", flush=True)
            continue
        files = [*spec["files"], "README.md", "LICENSE"]
        cached = next((candidate for candidate in (cache_root / name, cache_root / spec["model_id"])
                       if candidate != target and not model_errors(candidate, spec)), None)
        if cached is None and local_only:
            raise RuntimeError(f"{name}: {', '.join(errors)} in {target}; no verified copy in {cache_root}")
        if cached is None and not interpreter.is_file():
            raise RuntimeError("Install code/asr_runtime/.venv-funasr first; see docs/web-deployment.md")
        model_root.mkdir(parents=True, exist_ok=True)
        # Verify the new files before replacing anything in a user's model directory.
        with tempfile.TemporaryDirectory(dir=model_root, prefix=f".{name}-") as tmp:
            staging = Path(tmp)
            if cached is not None:
                print(f"{name}: reusing {cached}", flush=True)
                for filename in files:
                    if (cached / filename).is_file():
                        shutil.copy2(cached / filename, staging / filename)
            else:
                print(f"{name}: downloading {spec['model_id']} @ {spec['revision']}", flush=True)
                subprocess.run([
                    str(interpreter), "-c",
                    "import sys; from modelscope.hub.snapshot_download import snapshot_download; "
                    "snapshot_download(sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3], "
                    "allow_patterns=sys.argv[4:])",
                    spec["model_id"], spec["revision"], str(staging), *files,
                ], check=True)
            errors = model_errors(staging, spec)
            if errors:
                raise RuntimeError(f"{name}: {', '.join(errors)}; staged files failed verification")
            target.mkdir(parents=True, exist_ok=True)
            for filename in files:
                if (staging / filename).is_file():
                    (staging / filename).replace(target / filename)
            print(f"{name}: verified {target}", flush=True)


def quality_environment(model_root: Path, data_dir: Path, profile: str = "full") -> dict[str, str]:
    env = dict(os.environ)
    models = runtime_paths.model_directories(model_root)
    runtime = str(python_in(ASR_ROOT / ".venv-funasr"))
    scripts = ASR_ROOT / "scripts"
    env.update({
        "MEETING_COPILOT_DATA_DIR": str(data_dir),
        "MEETING_COPILOT_SOURCE_RUNTIME": "1",
        "MEETING_COPILOT_FUNASR_PYTHON": runtime,
        "MEETING_COPILOT_FUNASR_WORKER": str(scripts / "funasr_stream_worker.py"),
        "MEETING_COPILOT_FUNASR_ENGINE": "pytorch",
        "MEETING_COPILOT_FUNASR_MODEL_DIR": str(models.online),
        "MEETING_COPILOT_BATCH_FUNASR_PYTHON": runtime,
        "MEETING_COPILOT_BATCH_TRANSCRIBE_WORKER": str(scripts / "transcribe_funasr.py"),
        "MEETING_COPILOT_FILE_ASR_MODEL_DIR": str(models.offline),
        "MEETING_COPILOT_FILE_ASR_VAD_MODEL_DIR": str(models.vad),
        "MEETING_COPILOT_FILE_ASR_PUNC_MODEL_DIR": str(models.punc),
        "MEETING_COPILOT_REALTIME_REFINER_PYTHON": runtime,
        "MEETING_COPILOT_REALTIME_REFINER_WORKER": str(scripts / "funasr_offline_refiner_worker.py"),
        "MEETING_COPILOT_REALTIME_REFINER_MODEL": str(models.offline),
        "MEETING_COPILOT_REALTIME_REFINER_VAD_MODEL": str(models.vad),
        "MEETING_COPILOT_REALTIME_REFINER_PUNC_MODEL": str(models.punc),
        "MEETING_COPILOT_REALTIME_REFINER_HOTWORDS": str(ROOT / "configs/asr_hotwords.json"),
        "MEETING_COPILOT_REALTIME_REFINER_POLICY": "online_only" if profile == "live" else "prewarm",
        "MEETING_COPILOT_REALTIME_REFINER_PREWARM_TIMEOUT_SECONDS": "120",
        "MEETING_COPILOT_DIARIZATION_WORKER": str(scripts / "funasr_diarization_worker.py"),
        "MEETING_COPILOT_DIARIZATION_VAD_DIR": str(models.vad),
        "MEETING_COPILOT_DIARIZATION_CAMPLUS_DIR": str(models.camplus),
        "MEETING_COPILOT_REALTIME_COACH_RUNTIME": "direct" if profile == "live" else "pi",
        "MEETING_COPILOT_PI_LOCAL_REFLEX_FIRST": "0",
        "MEETING_COPILOT_PI_BRIDGE_PREWARM": "0",
        "MEETING_COPILOT_REALTIME_READY_CUTOFF_MS": "8000",
    })
    if legacy_runtime():
        env["MEETING_COPILOT_PI_BRIDGE_PREWARM"] = "0" if profile == "live" else "1"
        env["MEETING_COPILOT_PI_BRIDGE_ENTRY"] = str(BRIDGE / "src/bridge.mjs")
        env["MEETING_COPILOT_NODE_EXECUTABLE"] = shutil.which("node") or ""
    runtime_paths.apply_sherpa_launch_default(env, model_root)
    # Source deployment must not inherit an installed app's manifest/Python home
    # or an experimental ONNX worker path from the developer's machine.
    for key in ("MEETING_COPILOT_RUNTIME_MANIFEST", "PYTHONHOME",
                "MEETING_COPILOT_FUNASR_PYTHON_HOME", "MEETING_COPILOT_FUNASR_PYTHONPATH",
                "MEETING_COPILOT_REALTIME_REFINER_PYTHON_HOME", "MEETING_COPILOT_REALTIME_REFINER_PYTHONPATH"):
        env.pop(key, None)
    return env


def doctor(model_root: Path, data_dir: Path, profile: str = "full", startup_only: bool = False) -> dict:
    specs = selected_models(profile)
    if startup_only:
        return launch_checks.startup_report(ROOT, model_root, data_dir, specs)
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    env = quality_environment(model_root, data_dir, profile)
    check("frontend", (ROOT / "code/web_mvp/frontend_v2/dist/index.html").is_file(), "npm ci && npm run build")
    results = launch_checks.verify_profile(model_root, data_dir, specs, full=True)
    sherpa = runtime_paths.profile_model_path(model_root, data_dir, runtime_paths.SHERPA_MODEL_FOLDER)
    for name, errors in results.items():
        if name != runtime_paths.SHERPA_MODEL_FOLDER or sherpa.is_dir():
            check(f"model.{name}", not errors, ", ".join(errors))
    commands = [
        ("backend", [str(python_in(ROOT / "code/web_mvp/backend/.venv")), "-c",
                     "import fastapi,uvicorn,httpx,sounddevice; import imageio_ffmpeg as f; "
                     "import subprocess; subprocess.run([f.get_ffmpeg_exe(), '-version'],check=True,capture_output=True)"]),
        ("asr.dependencies", [str(python_in(ASR_ROOT / ".venv-funasr")), "-c", "import funasr,torch,torchaudio,soundfile"]),
    ]
    if sherpa.is_dir():
        commands.append(("sherpa.dependencies", [
            str(python_in(ASR_ROOT / ".venv-sherpa")), "-I", "-c",
            "import sys, numpy, sherpa_onnx; sys.exit(int(bool({'torch','funasr'} & sys.modules.keys())))",
        ]))
    if profile == "full" and legacy_runtime():
        commands.extend([
            ("pi.node_version", [env["MEETING_COPILOT_NODE_EXECUTABLE"] or "node", "-e",
                             "const [a,b]=process.versions.node.split('.').map(Number);process.exit(a>22||(a===22&&b>=19)?0:1)"]),
            ("pi.bridge", [env["MEETING_COPILOT_NODE_EXECUTABLE"] or "node", str(BRIDGE / "src/bridge.mjs"), "--smoke"]),
        ])
    for name, command in commands:
        try:
            result = subprocess.run(
                command, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=90,
            )
            # Never dump inherited configuration or provider secrets in diagnostics.
            check(name, result.returncode == 0, "ok" if result.returncode == 0 else f"exit={result.returncode}; check installation")
        except (OSError, subprocess.TimeoutExpired) as exc:
            check(name, False, type(exc).__name__)
    return {"ready": all(item["ok"] for item in checks), "checks": checks, "models": results,
            "profile": "web-live-v1" if profile == "live" else "web-quality-v1",
            "model_root": str(model_root), "data_dir": str(data_dir),
            "refiner_policy": env["MEETING_COPILOT_REALTIME_REFINER_POLICY"],
            "runtime": env["MEETING_COPILOT_REALTIME_COACH_RUNTIME"],
            "copilot_engine": "pi_legacy" if legacy_runtime() else "python",
            # Without opening the user's settings doctor can only detect an explicit veto.
            "realtime_coach_enabled": False if env.get(
                "MEETING_COPILOT_REALTIME_COACH_ENABLED", ""
            ).strip().lower() in {"0", "off", "false", "no"} else None,
            "provider": "configure and test in AI settings; doctor makes no remote AI call",
            "scope": "dependency/hash/bridge checks; not microphone or recognition-quality acceptance"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["models", "doctor", "start", "stop", "status"])
    parser.add_argument("--model-root", type=Path, default=DEFAULT_MODELS)
    parser.add_argument("--cache-root", type=Path, default=Path.home() / ".cache/modelscope/hub/models")
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--profile", choices=["live", "full"], default="full",
                        help="live: streaming ASR only, no Pi dependency; full: all five models and Pi")
    parser.add_argument("--prepare-models", action="store_true", help="install or reuse selected models before start")
    parser.add_argument("--local-only", action="store_true", help="require verified local files, never download models")
    parser.add_argument("--verify-models", action="store_true", help="启动前执行完整模型和运行时检查")
    args = parser.parse_args()
    model_root, data_dir = runtime_paths.resolve_model_root(args.model_root), args.data_dir.expanduser().resolve()
    if args.verify_models and args.command not in {"start", "doctor", "models"}:
        parser.error("--verify-models applies to start, doctor or models")
    if args.prepare_models and args.command != "start":
        parser.error("--prepare-models applies to start")
    if args.local_only and args.command != "models" and not args.prepare_models:
        parser.error("--local-only applies to models or start --prepare-models")
    if args.command == "models" or args.prepare_models:
        download_models(model_root, args.cache_root.expanduser().resolve(), args.profile, args.local_only)
    if args.command == "models":
        results = launch_checks.verify_profile(model_root, data_dir, selected_models(args.profile), full=True)
        print(json.dumps({"models": results}, ensure_ascii=False))
        return int(any(errors for name, errors in results.items()
                       if runtime_paths.profile_model_path(model_root, data_dir, name).is_dir()))
    if args.command in {"doctor", "start"}:
        if args.command == "start" and not (args.prepare_models or args.verify_models):
            report = doctor(model_root, data_dir, args.profile, True)
        else:
            report = doctor(model_root, data_dir, args.profile)
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        if not report["ready"]:
            return 1
        if args.command == "doctor":
            return 0
    command = [str(python_in(ROOT / "code/web_mvp/backend/.venv")),
               str(ROOT / "tools/workbench_server.py"), args.command,
               "--port", str(args.port), "--data-dir", str(data_dir),
               "--pid-file", str(data_dir / "server.pid"), "--log-file", str(data_dir / "server.log")]
    env = quality_environment(model_root, data_dir, args.profile)
    if args.command == "start":
        launch_checks.apply_daily_defaults(env, args.profile)
        command += ["--provider-mode", "inherit", "--realtime-refiner-policy", env["MEETING_COPILOT_REALTIME_REFINER_POLICY"],
                    "--realtime-coach-cutoff-ms", "8000"]
    return subprocess.run(command, cwd=ROOT, env=env, check=False).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
