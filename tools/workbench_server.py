#!/usr/bin/env python3
"""Start, stop, and inspect the local Talktrace Workbench backend."""

from __future__ import annotations

import argparse
import json
import math
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, TextIO


REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_BACKEND_ROOT = REPO_ROOT / "code" / "web_mvp" / "backend"
CORE_ROOT = REPO_ROOT / "code" / "core"
# This script also runs directly, outside an installed backend package.
sys.path.insert(0, str(WEB_BACKEND_ROOT))
try:
    from meeting_copilot_web_mvp import runtime_paths
    from meeting_copilot_web_mvp.asr import workbench_environment as launch
    from meeting_copilot_web_mvp.services import workbench_identity as identity
finally:
    sys.path.pop(0)


DEFAULT_PORT = 8765
GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS = 8
STOP_TIMEOUT_SECONDS = GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS + 4
STARTUP_HEALTH_TIMEOUT_SECONDS = 60
DEFAULT_RUN_ROOT = REPO_ROOT / "artifacts" / "tmp" / "workbench_server"
DEFAULT_DATA_DIR = runtime_paths.DEFAULT_RUNTIME_DATA_DIR
DEFAULT_PID_FILE = DEFAULT_RUN_ROOT / "workbench_server.pid"
DEFAULT_LOG_FILE = DEFAULT_RUN_ROOT / "workbench_server.log"
FRONTEND_V2_DIST_ROOT = REPO_ROOT / "code" / "web_mvp" / "frontend_v2" / "dist"
FRONTEND_V2_INDEX = FRONTEND_V2_DIST_ROOT / "index.html"
RUNTIME_IDENTITY_SCHEMA = identity.RUNTIME_IDENTITY_SCHEMA
APPLICATION_SCHEMA_VERSION = identity.APPLICATION_SCHEMA_VERSION
HEALTH_SERVICE = identity.HEALTH_SERVICE
MAX_JSON_PROBE_BYTES = identity.MAX_JSON_PROBE_BYTES
MAX_WORKBENCH_PROBE_BYTES = identity.MAX_WORKBENCH_PROBE_BYTES
MAX_IDENTITY_RECORD_BYTES = identity.MAX_IDENTITY_RECORD_BYTES
PI_COACH_SOURCE_ROOT = REPO_ROOT / "code" / "agent_runtime" / "pi_coach_bridge" / "src"
RUNTIME_SOURCE_ROOTS = (
    ("backend", WEB_BACKEND_ROOT / "meeting_copilot_web_mvp", frozenset({".py"})),
    ("core", CORE_ROOT / "meeting_copilot_core", frozenset({".py"})),
    ("frontend", FRONTEND_V2_DIST_ROOT, None),
    ("pi", PI_COACH_SOURCE_ROOT, frozenset({".mjs"})),
)
SECRET_PROVIDER_ENV_KEYS = launch.SECRET_PROVIDER_ENV_KEYS
REALTIME_REFINER_POLICY_CHOICES = launch.REALTIME_REFINER_POLICY_CHOICES
CORRECTION_PRICING_MODE_CHOICES = launch.CORRECTION_PRICING_MODE_CHOICES
REALTIME_COACH_CUTOFF_MIN_MS = launch.REALTIME_COACH_CUTOFF_MIN_MS
REALTIME_COACH_CUTOFF_MAX_MS = launch.REALTIME_COACH_CUTOFF_MAX_MS
read_pid = identity.read_pid
runtime_identity_file = identity.runtime_identity_file
process_start_marker = identity.process_start_marker
_read_runtime_identity = identity._read_runtime_identity
_remove_owned_runtime_records = identity._remove_owned_runtime_records
_local_response_bytes = identity._local_response_bytes
_runtime_identity_diagnostic = identity._runtime_identity_diagnostic

# Preserve the launcher API for callers that also inspect or validate cache roots.
MODELSCOPE_CACHE_ENV_KEYS = runtime_paths.MODELSCOPE_CACHE_ENV_KEYS
LOCAL_FILE_ASR_MODEL_CACHE_ENV = runtime_paths.LOCAL_FILE_ASR_MODEL_CACHE_ENV
FILE_ASR_MODEL_CACHE_LAYOUT = runtime_paths.FILE_ASR_MODEL_CACHE_LAYOUT
FILE_ASR_REQUIRED_MODEL_FILES = runtime_paths.FILE_ASR_REQUIRED_MODEL_FILES
_complete_file_asr_model = runtime_paths._complete_file_asr_model
_modelscope_file_asr_cache_candidates = runtime_paths._modelscope_file_asr_cache_candidates
discover_cached_file_asr_models = runtime_paths.discover_cached_file_asr_models


def build_uvicorn_command(*, port: int) -> list[str]:
    launcher = [sys._base_executable, "-m", "uvicorn"] if os.name == "nt" else ["uvicorn"]
    return launcher + [
        "meeting_copilot_web_mvp.app:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
        "--ws",
        "websockets-sansio",
        "--timeout-graceful-shutdown",
        str(GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS),
    ]


def build_child_env(
    *,
    data_dir: Path,
    provider_mode: str = "safe",
    realtime_refiner_policy: str | None = None,
    correction_pricing_mode: str | None = None,
    realtime_coach_cutoff_ms: int | None = None,
    managed: bool = False,
) -> dict[str, str]:
    return launch.build_child_env(
        repo_root=REPO_ROOT, backend_root=WEB_BACKEND_ROOT, core_root=CORE_ROOT,
        data_dir=data_dir, provider_mode=provider_mode, managed=managed,
        realtime_refiner_policy=realtime_refiner_policy, correction_pricing_mode=correction_pricing_mode,
        realtime_coach_cutoff_ms=realtime_coach_cutoff_ms,
    )


def popen_platform_options() -> dict[str, Any]:
    if os.name == "nt":
        return {
            "creationflags": subprocess.CREATE_NO_WINDOW
            | subprocess.CREATE_NEW_PROCESS_GROUP,
        }
    return {"start_new_session": True}


def pid_running(pid: int) -> bool:
    if os.name == "nt":
        return process_start_marker(pid) is not None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        raise


def is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def runtime_source_fingerprint() -> str:
    # Only an absent Pi package is optional. A broken installation must still
    # fail validation, and adding or removing the package changes the identity.
    roots = tuple(entry for entry in RUNTIME_SOURCE_ROOTS if entry[0] != "pi" or entry[1].parent.exists())
    return identity.runtime_source_fingerprint(roots)


def write_runtime_identity(*, pid_file: Path, pid: int, port: int) -> None:
    identity.write_runtime_identity(
        pid_file=pid_file, pid=pid, port=port, process_start_marker=process_start_marker,
        runtime_source_fingerprint=runtime_source_fingerprint,
    )


def managed_runtime_provenance(*, port: int | None, pid_file: Path) -> dict[str, Any]:
    return identity.managed_runtime_provenance(
        port=port, pid_file=pid_file, pid_running=pid_running,
        process_start_marker=process_start_marker, runtime_source_fingerprint=runtime_source_fingerprint,
    )


def check_health(port: int, timeout_seconds: float = 1.0) -> dict[str, Any]:
    return identity.check_health(port, timeout_seconds, fetch=_local_response_bytes, index=FRONTEND_V2_INDEX)


def _terminate_started_process(
    process: subprocess.Popen[bytes],
    *,
    timeout_seconds: float = STOP_TIMEOUT_SECONDS,
) -> bool:
    if process.poll() is not None:
        return True
    try:
        process.terminate()
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            return False
    except OSError:
        return process.poll() is not None
    return process.poll() is not None


def _bind_health_to_managed_runtime(
    health: dict[str, Any],
    *,
    port: int,
    pid_file: Path,
) -> dict[str, Any]:
    contract_identity = health.get("runtime_identity")
    if not health.get("ok"):
        return health
    if not isinstance(contract_identity, dict):
        reason = "runtime_identity_contract_missing"
        identity = _runtime_identity_diagnostic(
            verified=False,
            reason=reason,
            checks={},
        )
        return {
            **health,
            "ok": False,
            "error": reason,
            "runtime_identity": identity,
        }

    provenance = managed_runtime_provenance(port=port, pid_file=pid_file)
    checks = {
        **dict(contract_identity.get("checks") or {}),
        **dict(provenance.get("checks") or {}),
    }
    verified = bool(contract_identity.get("verified") and provenance.get("verified"))
    reason = (
        "verified"
        if verified
        else str(provenance.get("reason") or "managed_runtime_unverified")
    )
    identity = _runtime_identity_diagnostic(
        verified=verified, reason=reason, checks=checks
    )
    return {
        **health,
        "ok": verified,
        **({} if verified else {"error": reason}),
        "runtime_identity": identity,
    }


def status_report(*, port: int, pid_file: Path) -> dict[str, Any]:
    pid = read_pid(pid_file)
    health = _bind_health_to_managed_runtime(
        check_health(port),
        port=port,
        pid_file=pid_file,
    )
    running = bool(health.get("ok"))
    return {
        "status": "running" if running else "not_running",
        "port": port,
        "pid": pid,
        "pid_running": bool(pid and pid_running(pid)),
        "health_ok": running,
        "runtime_identity_verified": running,
        "health": health,
        "health_url": f"http://127.0.0.1:{port}/health",
        "workbench_url": f"http://127.0.0.1:{port}/workbench",
        "pid_file": str(pid_file),
    }


def startup_health_timeout_seconds(env: dict[str, str]) -> float:
    """Give explicit guarded cold prewarm its budget before supervising health."""
    if env.get("MEETING_COPILOT_REALTIME_REFINER_POLICY") != "prewarm":
        return float(STARTUP_HEALTH_TIMEOUT_SECONDS)
    try:
        prewarm = float(env.get("MEETING_COPILOT_REALTIME_REFINER_PREWARM_TIMEOUT_SECONDS", "60"))
    except (TypeError, ValueError):
        prewarm = 60.0
    if not math.isfinite(prewarm) or prewarm <= 0:
        prewarm = 60.0
    return min(240.0, max(float(STARTUP_HEALTH_TIMEOUT_SECONDS), prewarm + 30.0))


def _spawn_workbench(command, env, log_file):
    with log_file.open("ab") as log_handle:
        return subprocess.Popen(
            command, cwd=WEB_BACKEND_ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=log_handle, stderr=subprocess.STDOUT, **popen_platform_options(),
        )


def _await_startup(*, process, env, port, pid_file, log_file, data_dir, provider_mode):
    startup_budget = startup_health_timeout_seconds(env)
    deadline = time.time() + startup_budget
    health = {"ok": False, "error": "not checked"}
    while time.time() < deadline:
        health = _bind_health_to_managed_runtime(
            check_health(port),
            port=port,
            pid_file=pid_file,
        )
        if health.get("ok"):
            break
        if process.poll() is not None:
            break
        time.sleep(0.2)
    if not health.get("ok"):
        cleanup_complete = _terminate_started_process(process)
        if cleanup_complete:
            _remove_owned_runtime_records(pid_file=pid_file, pid=process.pid)
        return {
            "status": "blocked_start_failed",
            "port": port,
            "pid": process.pid,
            "returncode": process.poll(),
            "startup_health_budget_seconds": startup_budget,
            "health": health,
            "owned_process_cleanup": (
                "complete" if cleanup_complete else "blocked_process_still_running"
            ),
            "log_file": str(log_file),
            "pid_file": str(pid_file),
        }
    return {
        "status": "started",
        "port": port,
        "pid": process.pid,
        "health_ok": True,
        "health": health,
        "health_url": f"http://127.0.0.1:{port}/health",
        "workbench_url": f"http://127.0.0.1:{port}/workbench",
        "data_dir": str(data_dir),
        "log_file": str(log_file),
        "pid_file": str(pid_file),
        "provider_mode": provider_mode,
        "realtime_refiner_policy": env.get("MEETING_COPILOT_REALTIME_REFINER_POLICY"),
        "startup_health_budget_seconds": startup_budget,
    }


def start_server(
    *,
    port: int,
    pid_file: Path,
    log_file: Path,
    data_dir: Path,
    provider_mode: str = "safe",
    realtime_refiner_policy: str | None = None,
    correction_pricing_mode: str | None = None,
    realtime_coach_cutoff_ms: int | None = None,
    verify_models: bool = False,
) -> dict[str, Any]:
    data_dir = runtime_paths.workbench_data_root(data_dir, REPO_ROOT)
    current = status_report(port=port, pid_file=pid_file)
    if current["health_ok"]:
        return {**current, "status": "already_running"}
    if is_port_open(port):
        identity = current.get("health", {}).get("runtime_identity")
        return {
            "status": "blocked_port_in_use",
            "port": port,
            "health_url": f"http://127.0.0.1:{port}/health",
            "workbench_url": f"http://127.0.0.1:{port}/workbench",
            "safe_to_kill_existing_process": False,
            "reason": "port is open but the current managed runtime identity is not verified",
            **({"runtime_identity": identity} if isinstance(identity, dict) else {}),
        }

    pid_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    env = build_child_env(
        data_dir=data_dir, provider_mode=provider_mode,
        realtime_refiner_policy=realtime_refiner_policy,
        correction_pricing_mode=correction_pricing_mode,
        realtime_coach_cutoff_ms=realtime_coach_cutoff_ms,
        managed=True,
    )
    verification = launch.inspect_models(env, force=verify_models)
    if verify_models and any(verification.values()):
        return {"status": "blocked_model_verification", "models": verification}
    process = _spawn_workbench(build_uvicorn_command(port=port), env, log_file)
    try:
        pid_file.write_text(str(process.pid), encoding="utf-8")
        write_runtime_identity(pid_file=pid_file, pid=process.pid, port=port)
    except OSError:
        cleanup_complete = _terminate_started_process(process)
        if cleanup_complete:
            _remove_owned_runtime_records(pid_file=pid_file, pid=process.pid)
        return {
            "status": "blocked_start_failed", "port": port, "pid": process.pid,
            "reason": "runtime_identity_record_unavailable", "safe_to_force_kill": False,
            "owned_process_cleanup": "complete" if cleanup_complete else "blocked_process_still_running",
        }
    report = _await_startup(
        process=process, env=env, port=port, pid_file=pid_file,
        log_file=log_file, data_dir=data_dir, provider_mode=provider_mode,
    )
    return {**report, "models": verification}


def stop_server(
    *,
    pid_file: Path,
    timeout_seconds: float = STOP_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    pid = read_pid(pid_file)
    if pid is None:
        return {"status": "not_running", "pid": None, "pid_file": str(pid_file)}
    if not pid_running(pid):
        pid_file.unlink(missing_ok=True)
        runtime_identity_file(pid_file).unlink(missing_ok=True)
        return {"status": "not_running", "pid": pid, "pid_file": str(pid_file)}
    provenance = managed_runtime_provenance(port=None, pid_file=pid_file)
    if not provenance.get("owned"):
        identity = _runtime_identity_diagnostic(
            verified=False,
            reason=str(provenance.get("reason") or "managed_process_unverified"),
            checks=dict(provenance.get("checks") or {}),
        )
        return {
            "status": "blocked_foreign_process",
            "pid": pid,
            "pid_file": str(pid_file),
            "safe_to_kill_existing_process": False,
            "runtime_identity": identity,
        }
    os.kill(pid, signal.SIGTERM)
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if not pid_running(pid):
            pid_file.unlink(missing_ok=True)
            runtime_identity_file(pid_file).unlink(missing_ok=True)
            return {"status": "stopped", "pid": pid, "pid_file": str(pid_file)}
        time.sleep(0.2)
    return {
        "status": "blocked_stop_timeout",
        "pid": pid,
        "pid_file": str(pid_file),
        "safe_to_force_kill": False,
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["start", "stop", "status"])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--pid-file", type=Path, default=DEFAULT_PID_FILE)
    parser.add_argument("--log-file", type=Path, default=DEFAULT_LOG_FILE)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--provider-mode", choices=["safe", "inherit"], default="safe")
    parser.add_argument("--verify-models", action="store_true", help="启动前完整核验两种实时引擎的模型文件")
    parser.add_argument(
        "--realtime-refiner-policy",
        choices=sorted(REALTIME_REFINER_POLICY_CHOICES),
        default=None,
        help="实时本地 ASR 精修策略；默认使用 on_demand",
    )
    parser.add_argument(
        "--correction-pricing-mode",
        choices=sorted(CORRECTION_PRICING_MODE_CHOICES),
        default=None,
        help="转写精修计费策略；测试网关可显式使用 unmetered",
    )
    parser.add_argument(
        "--realtime-coach-cutoff-ms",
        type=int,
        default=None,
        help="实时 Pi 建议展示截止时间（1000-10000ms）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, *, out: TextIO = sys.stdout) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.command == "status":
        report = status_report(port=args.port, pid_file=args.pid_file)
    elif args.command == "start":
        report = start_server(
            port=args.port,
            pid_file=args.pid_file,
            log_file=args.log_file,
            data_dir=args.data_dir,
            provider_mode=args.provider_mode,
            realtime_refiner_policy=args.realtime_refiner_policy,
            correction_pricing_mode=args.correction_pricing_mode,
            realtime_coach_cutoff_ms=args.realtime_coach_cutoff_ms,
            verify_models=args.verify_models,
        )
    else:
        report = stop_server(pid_file=args.pid_file)
    json.dump(report, out, ensure_ascii=False, indent=2)
    out.write("\n")
    return 0 if not str(report.get("status", "")).startswith("blocked_") else 1


if __name__ == "__main__":
    raise SystemExit(main())
