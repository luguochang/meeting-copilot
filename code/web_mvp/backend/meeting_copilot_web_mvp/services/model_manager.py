"""One install job per single-worker workbench. No model weights enter this process."""
from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request

from .. import runtime_paths
from ..asr import model_verification
from ..asr.engine_lifecycle import EngineBusy, EngineController
from ..asr.engine_registry import SHERPA, EngineError
from .model_archive import ModelArchiveError, extract_archive, fetch_and_extract
from .model_catalog import DIRECTORY, MODEL_ID, catalog_entry, download_sources
from .model_upload import receive_archive


class ModelError(ValueError):
    """Safe to display to the local user."""


_BUSY = {"downloading", "uploading", "extracting", "verifying"}


def _progress(stage, downloaded=0, total=0, *, speed=0, error=None):
    return {
        "model_id": MODEL_ID, "status": stage, "stage": stage,
        "downloaded_bytes": downloaded, "total_bytes": total,
        "percent": min(100, int(100 * downloaded / total)) if total else 0,
        "speed_bps": speed, "error": error,
    }


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _inspect(directory: Path, ledger: Path, *, force=False) -> dict:
    files = model_verification.SHERPA_XASR_FILES
    result = {"used_bytes": 0}
    if _is_link(directory) or any(_is_link(directory / name) for name in files):
        return dict(result, **_progress("failed", error="模型目录或文件包含链接，请选择独立的本地目录。"))
    if not directory.exists():
        return dict(result, **_progress("not_installed", error="未找到轻量语音模型。"))
    if not directory.is_dir():
        return dict(result, **_progress("failed", error="模型目录与现有文件重名，请更换存储位置。"))
    present = [directory / name for name in files if (directory / name).is_file()]
    result["used_bytes"] = sum(item.stat().st_size for item in present)
    if not present:
        return dict(result, **_progress("not_installed", error="未找到模型文件，请下载轻量语音模型。"))
    errors = model_verification.verify_model(directory, files, ledger, force=force)
    if errors:
        reason, _, name = errors[0].partition(":")
        message = "缺少模型文件" if reason == "missing" else "模型 SHA-256 校验失败"
        return dict(result, **_progress("failed", error=f"{message}（{name}），请重新下载。"))
    return {**result, **_progress("ready"), "percent": 100}


def _writable_folder(raw: str) -> Path:
    value = raw.strip()
    if not value or "\x00" in value or value.startswith(("\\\\", "//")):
        raise ModelError("请输入有效的本地模型存储目录。")
    path = Path(value).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise ModelError("模型存储位置须为本机绝对路径，不能包含上级目录。")
    try:
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path) as handle:
            handle.write(b"ok")
        return path.resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        raise ModelError("无法写入模型目录，请选择有写入权限的本地文件夹。") from None


def _publish(staging: Path, target: Path) -> None:
    """Rename only complete trees. Retain an incomplete prior install for recovery."""
    previous = None
    if target.exists():
        if _is_link(target) or not target.is_dir():
            raise ModelError("目标不是独立模型目录，请更换存储位置。")
        if any(entry.name not in model_verification.SHERPA_XASR_FILES or
               _is_link(entry) or not entry.is_file() for entry in target.iterdir()):
            raise ModelError("目标文件夹有其他内容，已保留原文件，请另选模型存储位置。")
        previous = target.with_name(f".{target.name}.previous-{uuid.uuid4().hex}")
        os.replace(target, previous)
    try:
        os.replace(staging, target)
    except OSError:
        if previous is not None:
            os.replace(previous, target)
        raise


class ModelManager:
    def __init__(self, data_dir: Path, engines: EngineController, meetings=None):
        self.data_dir = data_dir
        self.engines = engines
        self.meetings = meetings
        self._lock = threading.RLock()
        self._worker = None
        self._cancel = threading.Event()
        self._job = None
        self._target = None
        self._closed = False

    def _directory(self) -> Path:
        return runtime_paths.sherpa_model_path(self.data_dir)

    def _check_idle(self):
        if self._closed:
            raise EngineBusy("工作台正在关闭。")
        if self._job and self._job["stage"] in _BUSY:
            if self._job.get("requested_source") == "local_archive":
                raise EngineBusy("正在导入本地模型包，请等待校验完成。")
            raise EngineBusy("正在在线下载模型，请先取消在线下载或等待下载完成。")
        if self.meetings and (self.meetings.list_active_recording_sessions() or
                              self.meetings.list_meetings_page(status="live", limit=1)["meetings"]):
            raise EngineBusy("会议或录音正在进行，请结束会议后再更改模型。")
        engine = self.engines.status()
        if engine["active_sessions"] or engine["status"] == "preparing":
            raise EngineBusy("录音或语音准备正在进行，请稍后再试。")

    def config(self) -> dict:
        with self._lock:
            path = runtime_paths.runtime_config_path(self.data_dir)
            settings = runtime_paths.read_runtime_config(self.data_dir)
            return {
                "models_dir": str(self._directory().parent), "config_path": str(path),
                "models_dir_locked": runtime_paths.sherpa_dir_locked(),
                "updated_at_ms": settings.get("updated_at_ms"),
            }

    def configure(self, models_dir: str) -> dict:
        with self._lock:
            self._check_idle()
            if runtime_paths.sherpa_dir_locked():
                raise EngineBusy("模型位置由 MEETING_COPILOT_SHERPA_MODEL_DIR 指定，请先移除该环境变量。")
            root = _writable_folder(models_dir)
            state = _inspect(root / DIRECTORY, self.data_dir, force=True)
            with self.engines.model_update():
                runtime_paths.write_runtime_config(self.data_dir, root)
                self._job = self._target = None
            return {**self.config(), "model": state}

    def status(self) -> dict:
        with self._lock:
            target = self._directory()
            job = self._job if self._target == target else None
            if job and job["stage"] in _BUSY:
                return dict(job)
            installation = _inspect(target, self.data_dir)
            if not job:
                return installation
            if installation["status"] == "ready":
                return {**job, "used_bytes": installation["used_bytes"]} if job["status"] == "ready" else installation
            if job["status"] in ("cancelled", "failed"):
                return {**job, "used_bytes": installation["used_bytes"]}
            return installation

    def catalog(self) -> dict:
        with self._lock:
            config = self.config()
            state = self.status()
            engine = self.engines.status()
            return {
                **config, "active_engine": engine["actual_engine"], "selected_engine": engine["requested_engine"],
                "models": [{**catalog_entry(), **state}], "download": dict(self._job) if self._job else None,
            }

    def _begin_job(self, target, stage, source, current, total=0):
        if runtime_paths.sherpa_dir_locked() and target.name != DIRECTORY:
            raise ModelError("环境变量指向自定义模型子目录，请在该目录手动安装或移除路径覆盖。")
        self._target = target
        self._cancel.clear()
        self._worker = None
        self._job = dict(
            _progress(stage, total=total), job_id=uuid.uuid4().hex,
            requested_source=source, current_source=current, fallback_reason=None,
        )

    def start(self, source="auto") -> dict:
        with self._lock:
            self._check_idle()
            self.config()
            target = self._directory()
            installed = _inspect(target, self.data_dir, force=True)
            if installed["status"] == "ready":
                return installed
            sources = download_sources(source)
            self._begin_job(target, "downloading", source, sources[0][0], catalog_entry()["download_bytes"])
            self._worker = threading.Thread(target=self._run, args=(target, sources), name="xasr-install", daemon=True)
            self._worker.start()
            return dict(self._job)

    def _reporter(self):
        started = time.monotonic()

        def report(stage, count, total):
            speed = int(count / max(time.monotonic() - started, 0.01)) if stage == "downloading" else 0
            with self._lock:
                self._job.update(_progress(stage, count, total, speed=speed))
        return report

    def _run(self, target, sources):
        try:
            self._download(target, sources)
            self._finish("ready")
        except InterruptedError:
            self._finish("cancelled")
        except (ModelArchiveError, ModelError, EngineError) as exc:
            self._finish("failed", str(exc))
        except Exception:
            self._finish("failed", "安装模型失败，请检查磁盘空间、文件夹权限和压缩包后重试。")

    def _finish(self, stage, error=None):
        with self._lock:
            self._job.update(status=stage, stage=stage, speed_bps=0, error=error)
            if stage == "ready":
                self._job["percent"] = 100
            return dict(self._job)

    def _attempt_directory(self, target):
        downloads = target.parent / ".downloads"
        if _is_link(downloads):
            raise ModelError("下载缓存目录是链接，请选择其他存储位置。")
        downloads.mkdir(parents=True, exist_ok=True)
        return tempfile.TemporaryDirectory(prefix=self._job["job_id"] + "-", dir=downloads)

    def _download(self, target, sources):
        # Each new origin gets a fresh file AND staging tree, including after bad hashes.
        reason = None
        for index, (source, url) in enumerate(sources):
            with self._lock:
                if self._cancel.is_set():
                    raise InterruptedError
                self._job.update(_progress("downloading", total=catalog_entry()["download_bytes"]))
                self._job.update(current_source=source, fallback_reason=reason)
            try:
                with self._attempt_directory(target) as tmp:
                    stage = Path(tmp) / "staging"
                    fetch_and_extract(Path(tmp) / "archive.part", stage, self._cancel, self._reporter(), url=url)
                    self._verify_publish(stage, target)
                return
            except ModelArchiveError as exc:
                if self._cancel.is_set():
                    raise InterruptedError from None
                if index + 1 == len(sources):
                    raise
                label = "主站加速源" if source == "site_mirror" else "GitHub 官方下载地址"
                reason = f"{label}未完成下载或校验。{exc}"

    def _verify_publish(self, staging: Path, target: Path):
        with self._lock:
            self._job.update(stage="verifying", status="verifying", speed_bps=0)
        verified = _inspect(staging, staging.parent, force=True)
        if verified["status"] != "ready":
            raise ModelArchiveError(verified["error"])
        with self._lock:
            if self._cancel.is_set():
                raise InterruptedError
            if self._directory() != target:
                raise ModelError("模型目录已改变，请在新目录重新安装。")
            with self.engines.model_update():
                if _inspect(target, self.data_dir, force=True)["status"] != "ready":
                    _publish(staging, target)
                    # Replace any previous target receipt with the new files' verified fingerprints.
                    installed = _inspect(target, self.data_dir, force=True)
                    if installed["status"] != "ready":
                        raise ModelError(installed["error"])
            self._job["used_bytes"] = verified["used_bytes"]

    def _extract_upload(self, part, target, total):
        self._reporter()("extracting", total, total)
        stage = part.parent / "staging"
        extract_archive(part, stage, self._cancel)
        self._verify_publish(stage, target)

    async def import_archive(self, request: Request):
        with self._lock:
            self._check_idle()
            self.config()
            target = self._directory()
            self._begin_job(target, "uploading", "local_archive", "local_archive")
        try:
            with self._attempt_directory(target) as tmp:
                part = Path(tmp) / "archive.part"
                total = await receive_archive(request, part, self._cancel, self._reporter())
                await run_in_threadpool(self._extract_upload, part, target, total)
            return self._finish("ready")
        except (InterruptedError, asyncio.CancelledError):
            self._finish("cancelled")
            raise
        except (ModelArchiveError, ModelError, EngineError) as exc:
            self._finish("failed", str(exc))
            raise
        except Exception:
            error = "模型导入失败，请核对压缩包是否完整、目录权限和磁盘空间。"
            self._finish("failed", error)
            raise ModelError(error) from None

    def activate(self):
        with self._lock:
            self._check_idle()
            state = _inspect(self._directory(), self.data_dir, force=True)
            if state["status"] != "ready":
                raise ModelError(state["error"])
            return self.engines.select(SHERPA, require_idle=True)

    def cancel(self):
        with self._lock:
            if not self._job or self._job["stage"] not in _BUSY:
                return self.status()
            if self._worker is None:
                raise EngineBusy("正在导入本地模型包，请等待导入完成。")
            self._cancel.set()
            worker = self._worker
        worker.join(timeout=10)
        return self.status()

    def close(self):
        with self._lock:
            self._closed = True
            self._cancel.set()
            worker = self._worker
        if worker and worker.is_alive():
            worker.join(timeout=10)
