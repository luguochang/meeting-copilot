"""Ownership and health checks for the source workbench supervisor.

Importable by the launcher without importing FastAPI or the application.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from typing import Any, Callable


RUNTIME_IDENTITY_SCHEMA = "meeting_copilot.workbench_runtime_identity.v1"
APPLICATION_SCHEMA_VERSION = "application-schema-migration-report.v1"
HEALTH_SERVICE = "meeting-copilot-web-mvp"
MAX_JSON_PROBE_BYTES = 64 * 1024
MAX_WORKBENCH_PROBE_BYTES = 2 * 1024 * 1024
MAX_IDENTITY_RECORD_BYTES = 16 * 1024


def read_pid(pid_file: Path) -> int | None:
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def runtime_identity_file(pid_file: Path) -> Path:
    return pid_file.with_name(f"{pid_file.name}.runtime-identity.json")


def runtime_source_fingerprint(roots) -> str:
    digest = hashlib.sha256()
    for label, root, suffixes in roots:
        if not root.is_dir():
            raise OSError(f"required runtime source root is unavailable: {label}")
        files = sorted(
            path
            for path in root.rglob("*")
            if path.is_file()
            and not path.is_symlink()
            and "__pycache__" not in path.parts
            and (suffixes is None or path.suffix in suffixes)
        )
        if not files:
            raise OSError(f"required runtime source root is empty: {label}")
        for path in files:
            relative = path.relative_to(root).as_posix()
            digest.update(label.encode("ascii"))
            digest.update(b"\0")
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            with path.open("rb") as source:
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
            digest.update(b"\0")
    return digest.hexdigest()


def _windows_process_marker(pid: int) -> str | None:
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        process = kernel32.OpenProcess(0x1000, False, pid)
        if not process:
            return None
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        exit_code = wintypes.DWORD()
        try:
            if not kernel32.GetProcessTimes(
                process,
                ctypes.byref(creation),
                ctypes.byref(exit_time),
                ctypes.byref(kernel),
                ctypes.byref(user),
            ):
                return None
            if not kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code)):
                return None
            if exit_code.value != 259:  # STILL_ACTIVE
                return None
        finally:
            kernel32.CloseHandle(process)
        created_at = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
        return hashlib.sha256(f"windows:{created_at}".encode("ascii")).hexdigest()
    except (AttributeError, OSError, ValueError):
        return None


def process_start_marker(pid: int) -> str | None:
    if os.name == "nt":
        return _windows_process_marker(pid)
    proc_stat = Path(f"/proc/{pid}/stat")
    try:
        raw_stat = proc_stat.read_text(encoding="utf-8")
        _, separator, trailing = raw_stat.rpartition(")")
        fields = trailing.split()
        if separator and len(fields) > 19:
            return hashlib.sha256(f"proc:{fields[19]}".encode("ascii")).hexdigest()
    except (OSError, UnicodeError):
        pass

    try:
        result = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            check=False,
            capture_output=True,
            text=True,
            timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    started_at = result.stdout.strip()
    if result.returncode != 0 or not started_at:
        return None
    return hashlib.sha256(started_at.encode("utf-8")).hexdigest()


def write_runtime_identity(
    *, pid_file: Path, pid: int, port: int,
    process_start_marker: Callable, runtime_source_fingerprint: Callable,
) -> None:
    identity_file = runtime_identity_file(pid_file)
    identity_file.parent.mkdir(parents=True, exist_ok=True)
    start_marker = process_start_marker(pid)
    if start_marker is None:
        raise OSError("process start marker is unavailable")
    payload = {
        "schema_version": RUNTIME_IDENTITY_SCHEMA,
        "pid": pid,
        "port": port,
        "process_start_marker": start_marker,
        "source_fingerprint": runtime_source_fingerprint(),
    }
    temporary = identity_file.with_name(f".{identity_file.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=True, separators=(",", ":"))
            output.write("\n")
        temporary.chmod(0o600)
        os.replace(temporary, identity_file)
    finally:
        temporary.unlink(missing_ok=True)


def _read_runtime_identity(pid_file: Path) -> dict[str, Any] | None:
    identity_file = runtime_identity_file(pid_file)
    try:
        if identity_file.stat().st_size > MAX_IDENTITY_RECORD_BYTES:
            return None
        payload = json.loads(identity_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _remove_owned_runtime_records(*, pid_file: Path, pid: int) -> None:
    if read_pid(pid_file) != pid:
        return
    pid_file.unlink(missing_ok=True)
    record = _read_runtime_identity(pid_file)
    if record is not None and record.get("pid") != pid:
        return
    runtime_identity_file(pid_file).unlink(missing_ok=True)



def managed_runtime_provenance(
    *, port: int | None, pid_file: Path,
    pid_running: Callable, process_start_marker: Callable, runtime_source_fingerprint: Callable,
) -> dict[str, Any]:
    checks = dict.fromkeys((
        "managed_launch_record", "pid_binding", "port_binding", "process_start_binding",
        "process_start_binding_available", "current_source_provenance",
    ), False)

    def result(reason, *, owned=False):
        return {"verified": reason == "verified", "owned": owned, "reason": reason, "checks": checks}

    pid = read_pid(pid_file)
    if pid is None:
        return result("managed_pid_missing")
    record = _read_runtime_identity(pid_file)
    if record is None or record.get("schema_version") != RUNTIME_IDENTITY_SCHEMA:
        return result("managed_launch_record_missing_or_invalid")
    checks["managed_launch_record"] = True
    record_pid = record.get("pid")
    checks["pid_binding"] = type(record_pid) is int and record_pid == pid and pid_running(pid)
    record_port = record.get("port")
    checks["port_binding"] = type(record_port) is int and record_port > 0 and (port is None or port == record_port)
    observed = process_start_marker(pid) if checks["pid_binding"] else None
    recorded = record.get("process_start_marker")
    checks["process_start_binding_available"] = bool(isinstance(recorded, str) and recorded and observed)
    if checks["process_start_binding_available"]:
        checks["process_start_binding"] = hmac.compare_digest(recorded, observed)
    if not (checks["pid_binding"] and checks["port_binding"] and checks["process_start_binding"]):
        return result("managed_process_binding_mismatch")
    try:
        current = runtime_source_fingerprint()
    except OSError:
        return result("current_source_provenance_unavailable", owned=True)
    fingerprint = record.get("source_fingerprint")
    if not isinstance(fingerprint, str) or not hmac.compare_digest(current, fingerprint):
        return result("current_source_provenance_mismatch", owned=True)
    checks["current_source_provenance"] = True
    return result("verified", owned=True)


def _local_response_bytes(
    *, port: int, path: str, timeout_seconds: float, max_bytes: int
) -> bytes:
    connection = HTTPConnection("127.0.0.1", port, timeout=timeout_seconds)
    try:
        try:
            connection.request("GET", path, headers={"Connection": "close"})
            response = connection.getresponse()
        except HTTPException as exc:
            raise OSError("local runtime probe returned malformed HTTP") from exc
        if response.status != 200:
            raise OSError("local runtime probe returned a non-success status")
        body = response.read(max_bytes + 1)
    finally:
        connection.close()
    if len(body) > max_bytes:
        raise OSError("local runtime probe exceeded its response limit")
    return body


def _runtime_identity_diagnostic(
    *,
    verified: bool,
    reason: str,
    checks: dict[str, bool],
) -> dict[str, Any]:
    return {
        "schema_version": RUNTIME_IDENTITY_SCHEMA,
        "verified": verified,
        "reason": reason,
        "checks": checks,
    }


def check_health(port: int, timeout_seconds: float, *, fetch: Callable, index: Path) -> dict[str, Any]:
    checks = {
        "loopback_transport": True, "health_contract": False,
        "application_schema_contract": False, "workbench_asset_provenance": False,
    }
    safe = {}

    def result(reason: str, with_body: bool = True):
        ok = reason == "verified"
        identity = _runtime_identity_diagnostic(verified=ok, reason=reason, checks=checks)
        return {
            "ok": ok, "runtime_identity": identity,
            **({} if ok else {"error": reason}),
            **({"body": safe} if with_body else {}),
        }

    def response(path: str, limit: int = MAX_JSON_PROBE_BYTES):
        return fetch(port=port, path=path, timeout_seconds=timeout_seconds, max_bytes=limit)

    try:
        health = json.loads(response("/health"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return result("health_contract_unavailable", with_body=False)
    if not isinstance(health, dict) or health.get("status") != "ok" or health.get("service") != HEALTH_SERVICE:
        return result("health_contract_mismatch")
    checks["health_contract"] = True
    safe.update(status="ok", service=HEALTH_SERVICE)
    try:
        schema = json.loads(response("/v2/diagnostics/application-schema"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return result("application_schema_contract_unavailable")
    if not isinstance(schema, dict) or schema.get("schema_version") != APPLICATION_SCHEMA_VERSION:
        return result("application_schema_contract_mismatch")
    checks["application_schema_contract"] = True
    try:
        expected = index.read_bytes()
        served = response("/workbench", MAX_WORKBENCH_PROBE_BYTES)
    except OSError:
        return result("workbench_asset_provenance_unavailable")
    if not hmac.compare_digest(hashlib.sha256(served).digest(), hashlib.sha256(expected).digest()):
        return result("workbench_asset_provenance_mismatch")
    checks["workbench_asset_provenance"] = True
    return result("verified")
