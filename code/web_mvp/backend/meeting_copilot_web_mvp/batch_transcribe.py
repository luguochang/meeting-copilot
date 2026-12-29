"""Resolve and run the local file-transcription runtime."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping

from meeting_copilot_web_mvp import asr_resource_guard
from meeting_copilot_web_mvp.logging_config import get_logger
from .asr.engine_registry import FUNASR, SHERPA
from .asr.registry import get_asr_engine
from .services import batch_funasr, batch_runtime, file_asr_profile, sherpa_batch_transcribe
from .services.batch_runtime import (
    _COMPONENT_ENV as _COMPONENT_ENV,
    _SUPPORTED_IMPORT_EXTENSIONS as _SUPPORTED_IMPORT_EXTENSIONS,
    _RUNTIME_MANIFEST_ENV, _component_status, _forbidden_runtime_path,
)

_log = get_logger("meeting_copilot_web_mvp.batch_transcribe")

_SOURCE_RUNTIME_ENV = "MEETING_COPILOT_SOURCE_RUNTIME"
_SOURCE_ROOT = Path(__file__).resolve().parents[4]
_VIDEO_EXTENSIONS = {".mp4", ".mov"}
_AUDIO_NEEDS_CONVERT = {".mp3", ".m4a", ".aac", ".flac"}
_ffmpeg_path: str | None = None
_ffmpeg_packaged_mode: bool | None = None
_resource_lock = threading.Lock()
_last_resource_error_code: str | None = None
_last_resource_check: dict[str, Any] | None = None


def runtime_status() -> dict[str, Any]:
    """Return cached diagnostics; reading status never probes or starts ASR."""
    with _resource_lock:
        return {"resource": {
            "last_error_code": _last_resource_error_code,
            "last_check": deepcopy(_last_resource_check),
        }}


def _windows_resource_guard_enabled() -> bool:
    return os.name == "nt"


def _record_resource_failure(error: asr_resource_guard.AsrResourceError) -> None:
    global _last_resource_error_code, _last_resource_check
    with _resource_lock:
        _last_resource_error_code = error.code
        if isinstance(getattr(error, "capacity_check", None), dict):
            _last_resource_check = deepcopy(error.capacity_check)


def _check_resource_capacity(profile: Any, *, input_bytes: int = 0) -> None:
    global _last_resource_check
    try:
        check = asr_resource_guard.check_capacity(profile, input_bytes=input_bytes)
        if check is None or not check.checked:
            raise asr_resource_guard.AsrResourceError("asr_resource_probe_failed")
    except asr_resource_guard.AsrResourceError as error:
        _record_resource_failure(error)
        raise
    if check is not None:
        with _resource_lock:
            _last_resource_check = check.as_dict()


def _normalized_pcm_bytes(path: Path) -> int:
    """Read only the WAV header, without allocating the audio buffer."""
    try:
        with wave.open(str(path), "rb") as audio:
            return audio.getnframes() * audio.getnchannels() * audio.getsampwidth()
    except (OSError, EOFError, wave.Error):
        # Preserve the worker's existing invalid/unknown-format handling.
        return 0


def _release_lease_after_owned_exit(process: Any, lease: Any, monitor: Any = None) -> None:
    """Keep admission closed when cleanup cannot establish owned-process exit."""
    def wait_for_exit() -> None:
        try:
            process.wait()
        except Exception:
            if process.poll() is None:
                return
        if monitor is not None:
            monitor.wait_closed()
        if process.poll() is not None and (monitor is None or not monitor.is_alive):
            lease.release()

    threading.Thread(
        target=wait_for_exit, name="file-asr-owned-exit", daemon=True,
    ).start()


def _remove_converted_after_owned_exit(path: Path, lease: Any) -> None:
    def cleanup() -> None:
        while not lease.is_released:
            time.sleep(0.1)
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            _log.warning("batch.converted_audio.cleanup_failed", error_class=type(error).__name__)
    threading.Thread(target=cleanup, name="file-asr-owned-audio-cleanup", daemon=True).start()


def _run_guarded_batch(
    command: list[str], *, env: dict[str, str], timeout: int, input_bytes: int,
) -> subprocess.CompletedProcess[str]:
    try:
        lease = asr_resource_guard.cold_start_lease()
    except asr_resource_guard.AsrResourceError as error:
        error.execution_phase = "before_spawn"
        raise
    process = None
    monitor = None
    primary_error: BaseException | None = None
    try:
        # Recheck while holding the shared cold lease, immediately before spawn.
        _check_resource_capacity(asr_resource_guard.COLD_LOAD_PROFILE, input_bytes=input_bytes)
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        monitor = asr_resource_guard.OwnedPopenMonitor(process)
        monitor.start()
        stdout, stderr = process.communicate(timeout=timeout)
        if not monitor.close():
            raise asr_resource_guard.AsrResourceError("asr_resource_guard_triggered")
        monitor.raise_if_failed()
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    except BaseException as error:
        primary_error = error
        raise
    finally:
        _close_batch(process, monitor, lease, primary_error)


def _close_batch(process, monitor, lease, primary_error):
    cleanup_failed = False
    if monitor is not None:
        try:
            if not monitor.close():
                cleanup_failed = True
            if process.poll() is None:
                monitor.stop_owned()
            if primary_error is not None and process.poll() is not None:
                # Drain both pipes after a timeout/guard stop without a
                # second process or any PID-based cleanup.
                process.communicate(timeout=2)
        except Exception:
            cleanup_failed = True
    cleanup_pending = process is not None and (process.poll() is None or (monitor is not None and monitor.is_alive))
    if cleanup_pending:
        # A failed kill/wait is not evidence that the model has gone away.
        _release_lease_after_owned_exit(process, lease, monitor)
        cleanup_failed = True
    else:
        lease.release()
    def annotate(error: BaseException) -> None:
        if isinstance(error, asr_resource_guard.AsrResourceError):
            error.execution_phase = "before_spawn" if process is None else "inference_or_cleanup"
            error.owned_cleanup_lease = lease if cleanup_pending else None
    if primary_error is not None:
        annotate(primary_error)
    if not isinstance(primary_error, asr_resource_guard.AsrResourceError):
        if monitor is not None:
            try:
                monitor.raise_if_failed()
            except asr_resource_guard.AsrResourceError as error:
                annotate(error)
                raise
        if cleanup_failed:
            error = asr_resource_guard.AsrResourceError("asr_resource_guard_triggered")
            annotate(error)
            raise error


def _source_runtime_path_allowed(path: Path, environ: Mapping[str, str], name: str) -> bool:
    """Allow only the repository's explicit source interpreter/converter.

    Installed bundles still use their sealed inventory. This does not admit
    model caches, arbitrary virtual environments, or another checkout.
    """
    if environ.get(_SOURCE_RUNTIME_ENV) != "1" or environ.get(_RUNTIME_MANIFEST_ENV):
        return False
    relative_root = {
        "funasr_python": "code/asr_runtime/.venv-funasr",
        "converter": "code/web_mvp/backend/.venv",
    }.get(name)
    if relative_root is None:
        return False
    try:
        path.expanduser().resolve(strict=False).relative_to(
            (_SOURCE_ROOT / relative_root).resolve(strict=False),
        )
    except ValueError:
        return False
    return True


def _resolve_runtime_components(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    return batch_runtime.resolve_components(environ, allow_source=_source_runtime_path_allowed)


def _get_ffmpeg(
    *,
    packaged_mode: bool | None = None,
    bundle_root: Path | None = None,
    sealed_path: Path | None = None,
) -> str | None:
    global _ffmpeg_path, _ffmpeg_packaged_mode
    if packaged_mode is None:
        packaged_mode = bool(str(os.environ.get(_RUNTIME_MANIFEST_ENV) or "").strip())
    if packaged_mode:
        _ffmpeg_path = None
        _ffmpeg_packaged_mode = True
        if bundle_root is None or sealed_path is None:
            _log.warning("ffmpeg.packaged_sealed_component_missing")
            return None
        candidate = Path(os.path.abspath(sealed_path))
        try:
            candidate.resolve(strict=False).relative_to(bundle_root.resolve(strict=False))
        except ValueError:
            _log.warning("ffmpeg.packaged_path_outside_bundle", path=str(candidate))
            return None
        if not candidate.is_file():
            _log.warning("ffmpeg.packaged_path_missing", path=str(candidate))
            return None
        _ffmpeg_path = str(candidate)
        _log.info("ffmpeg.resolved_packaged", path=_ffmpeg_path)
        return _ffmpeg_path
    if _ffmpeg_path is not None and _ffmpeg_packaged_mode == packaged_mode:
        return _ffmpeg_path
    _ffmpeg_path = None
    _ffmpeg_packaged_mode = packaged_mode
    try:
        import imageio_ffmpeg

        candidate = Path(imageio_ffmpeg.get_ffmpeg_exe()).expanduser().resolve(strict=False)
        allowed = True
        if _forbidden_runtime_path(candidate) and not _source_runtime_path_allowed(
            candidate, os.environ, "converter",
        ):
            _log.warning("ffmpeg.forbidden_path", path=str(candidate))
            allowed = False
        if allowed:
            _ffmpeg_path = str(candidate)
            _log.info("ffmpeg.resolved", path=_ffmpeg_path)
            return _ffmpeg_path
    except ImportError:
        _log.warning("ffmpeg.imageio_not_installed")
    except Exception as exc:
        _log.warning("ffmpeg.resolve_failed", error=str(exc))
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        _ffmpeg_path = system_ffmpeg
        _log.info("ffmpeg.resolved_system_binary", path=system_ffmpeg)
        return _ffmpeg_path
    return None


def ensure_wav_16k_mono(input_path: Path) -> Path:
    """Convert any audio/video file to 16kHz mono WAV using ffmpeg.

    All files (including .wav) are converted to ensure correct sample rate
    and channel count for FunASR's 16kHz mono requirement.
    """
    suffix = input_path.suffix.lower()
    if suffix not in _VIDEO_EXTENSIONS and suffix not in _AUDIO_NEEDS_CONVERT and suffix != ".wav":
        return input_path  # unknown format, let FunASR handle it

    runtime = _resolve_runtime_components()
    converter = runtime["components"]["converter"]
    converter_ready = _component_status("converter", converter)["status"] == "ready"
    ffmpeg = _get_ffmpeg(
        packaged_mode=runtime["packaged_mode"],
        bundle_root=runtime["bundle_root"],
        sealed_path=converter["path"]
        if runtime["packaged_mode"] and converter_ready
        else None,
    )
    if ffmpeg is None:
        if suffix == ".wav":
            return input_path
        raise RuntimeError(
            f"文件格式 {suffix} 需要ffmpeg转换，但ffmpeg未安装。"
            "请运行 pip install imageio-ffmpeg 安装。"
        )
    # Reserve our own sibling. Never overwrite a user's same-stem recording.
    with tempfile.NamedTemporaryFile(dir=input_path.parent, prefix=".import-", suffix=".16k.wav", delete=False) as f:
        output_path = Path(f.name)
    complete = False
    try:
        proc = subprocess.run(
            [ffmpeg, "-i", str(input_path), "-vn", "-ar", "16000",
             "-ac", "1", "-f", "wav", "-y", str(output_path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg转码失败: {proc.stderr[-400:]}")
        _log.info("ffmpeg.converted", input=str(input_path), output=str(output_path))
        complete = True
        return output_path
    except subprocess.TimeoutExpired:
        raise RuntimeError("ffmpeg转码超时（超过120秒）") from None
    finally:
        if not complete:
            output_path.unlink(missing_ok=True)


def capability_status(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Return concrete local file-ASR and advertised import-format capabilities."""
    return file_asr_profile.describe(_resolve_runtime_components(environ), environ, _get_ffmpeg)


def import_format_capability(
    path_or_extension: Path | str,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    raw = str(path_or_extension).strip().lower()
    extension = raw if raw.startswith(".") and "/" not in raw else Path(raw).suffix.lower()
    capability = capability_status(environ)
    item = capability["formats"].get(extension.lstrip("."))
    if item is None:
        return {
            "format": extension,
            "supported": False,
            "available": False,
            "status": "unsupported_import_format",
            "missing_components": [],
        }
    return {
        "format": extension,
        "supported": True,
        "available": bool(item["available"]),
        "status": "ready"
        if item["available"]
        else "format_converter_not_installed"
        if capability["available"]
        else capability["status"],
        "missing_components": list(item["missing_components"]),
    }


def is_available() -> bool:
    return bool(capability_status()["available"])


def inspect_file_asr(data_dir: Path | None) -> tuple[bool, str]:
    """Capture the provider selected by the same compatibility probe, without rehashing."""
    with file_asr_profile.workspace(data_dir) as selection:
        return is_available(), selection.provider


def transcribe_file_report(
    audio_path: Path,
    timeout: int = 180,
    *,
    preserve_preprocessed: bool = False,
) -> dict[str, Any]:
    capability = capability_status()
    light = capability.get("provider") == sherpa_batch_transcribe.PROVIDER
    if not capability["available"]:
        if light:
            raise RuntimeError(sherpa_batch_transcribe.MISSING_MODEL_MESSAGE)
        missing = ", ".join(capability["missing_components"] or capability["invalid_components"])
        raise RuntimeError(f"本地文件转写组件未安装或配置无效: {missing}")
    engine = get_asr_engine(SHERPA if light else FUNASR)
    return engine.transcribe_file(
        audio_path, timeout, normalize=ensure_wav_16k_mono,
        preserve_preprocessed=preserve_preprocessed, data_dir=file_asr_profile.current_workspace(),
    )


def _transcribe_legacy_file(audio_path: Path, timeout: int, preserve_preprocessed: bool) -> dict[str, Any]:
    global _last_resource_error_code
    runtime = _resolve_runtime_components()
    guarded = _windows_resource_guard_enabled()
    if guarded:
        try:
            _check_resource_capacity(asr_resource_guard.WARM_INFERENCE_PROFILE)
        except asr_resource_guard.AsrResourceError as error:
            error.execution_phase = "before_spawn"
            raise
    wav_path = ensure_wav_16k_mono(audio_path)
    _log.info("batch.transcribe.start", audio=str(wav_path), original=str(audio_path))
    resource_failure: asr_resource_guard.AsrResourceError | None = None
    try:
        command, child_env = batch_funasr.worker_command(runtime, wav_path)
        if guarded:
            proc = _run_guarded_batch(
                command, env=child_env, timeout=timeout,
                input_bytes=_normalized_pcm_bytes(wav_path),
            )
        else:
            proc = subprocess.run(
                command, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, env=child_env,
            )
        if proc.returncode != 0:
            _log.error("batch.transcribe.failed", returncode=proc.returncode, stderr=proc.stderr[-400:])
            raise RuntimeError(f"本地文件转写失败: {proc.stderr[-300:]}")
        item = batch_funasr.parse_result(proc.stdout)
        if preserve_preprocessed:
            item["normalized_audio_path"] = str(wav_path)
        _log.info("batch.transcribe.end", chars=len(str(item.get("text") or "")))
        with _resource_lock:
            _last_resource_error_code = None
        return item
    except asr_resource_guard.AsrResourceError as error:
        resource_failure = error
        _record_resource_failure(error)
        raise
    finally:
        if wav_path != audio_path and not preserve_preprocessed:
            try:
                wav_path.unlink(missing_ok=True)
            except OSError as error:
                if resource_failure is None:
                    raise
                owned = resource_failure.owned_cleanup_lease
                if owned is not None and not owned.is_released:
                    _remove_converted_after_owned_exit(wav_path, owned)
                else:
                    _log.warning("batch.converted_audio.cleanup_failed", error_class=type(error).__name__)


def transcribe_file(audio_path: Path, timeout: int = 180) -> str:
    return str(transcribe_file_report(audio_path, timeout=timeout).get("text") or "")
