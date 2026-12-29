"""Own one realtime engine per workbench. Admission covers recording seal and final commits."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from .. import asr_refiner
from ..runtime_paths import resolve_data_root
from .constants import _log
from .engine_registry import FUNASR, SHERPA, EngineError, engine_spec
from .registry import get_asr_engine, supports_engine
from .engine_workers import EngineWorkers, current_engine


class EngineBusy(EngineError):
    pass


def _preference(path: Path | None) -> str:
    if path and path.is_file():
        try:
            name = json.loads(path.read_text(encoding="utf-8")).get("engine")
            if supports_engine(name):
                return name
        except (ValueError, OSError, AttributeError):
            pass
    name = os.getenv("MEETING_COPILOT_ASR_ENGINE", SHERPA)
    return name if supports_engine(name) else SHERPA


def _idle_seconds():
    try:
        return max(1, min(3600, int(os.getenv("MEETING_COPILOT_ASR_IDLE_SECONDS", "60"))))
    except ValueError:
        return 60


class EngineController:
    def __init__(self, data_dir: Path | None, *, factory=EngineWorkers, registry=None, allow_demo=False):
        self._path = Path(data_dir) / "asr-engine.json" if data_dir else None
        self._data_dir = Path(data_dir) if data_dir else resolve_data_root()
        self._lock = threading.RLock()
        self._operation = threading.Lock()
        self._finished = threading.Event()
        self._finished.set()
        self._timer = None
        self._manager = None
        self.allow_demo = allow_demo
        self._factory = factory
        self._default_registry = partial(engine_spec, data_dir=self._data_dir)
        self._registry = registry or self._default_registry
        self._selected = _preference(self._path)
        self._loading = None
        self._pending = None
        self._active = 0
        self._closed = False
        self._released = False
        self._failure = ""
        self._notice = ""
        self._idle = _idle_seconds()

    @property
    def capture_engine(self):
        with self._lock:
            return self._loading or self._selected

    def _persist(self, name):
        if self._path is not None:
            self._path.parent.mkdir(exist_ok=True, parents=True)
            tmp = self._path.with_suffix(f".{uuid.uuid4().hex}.tmp")
            try:
                tmp.write_text(json.dumps({"engine": name}), encoding="utf-8")
                tmp.replace(self._path)
            finally:
                tmp.unlink(missing_ok=True)

    def _disarm(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None

    def _arm(self):
        self._disarm()
        if self._active or self._closed or self._loading or not self._manager:
            return
        self._timer = threading.Timer(self._idle, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _expire(self):
        with self._lock:
            if self._timer is not threading.current_thread():
                return
            try:
                self.release()
            except EngineError as exc:
                self._notice = str(exc)
                self._arm()

    def _stop(self):
        if self._manager is not None:
            self._manager.shutdown()
            if self._manager.status()["process_running"]:
                raise EngineError("旧语音进程尚未退出，已取消切换。")
            self._manager = None
        if not asr_refiner.refiner_worker_status().get("idle_unload_blocked_by_active_meeting"):
            asr_refiner.shutdown_refiner_worker()

    def release(self):
        with self._lock:
            if self._active or self._loading:
                raise EngineBusy("会议或语音准备仍在进行，暂不能释放。")
            self._disarm()
            self._stop()
            self._released = True
            self._notice = ""
            return self.status()

    def close(self):
        with self._lock:
            self._closed = True
            self._disarm()
        with self._operation, self._lock:
            if self._manager:
                self._stop()

    def adopt_prewarm(self, manager):
        """Transfer the explicit legacy FunASR warm-up to the same idle timer."""
        if manager:
            with self._lock:
                self._manager = manager
                self._selected = FUNASR
                self._arm()

    @contextmanager
    def capture(self):
        with self._lock:
            self._disarm()
            self._active += 1
        token = current_engine.set(self)
        try:
            yield
        finally:
            current_engine.reset(token)
            with self._lock:
                self._active -= 1
                if not self._active and self._pending and not self._loading:
                    self._begin(self._pending, persist=True)
                else:
                    self._arm()

    @contextmanager
    def model_update(self):
        """Serialize the short path/installation commit with capture admission."""
        with self._lock:
            if self._closed or self._active or self._loading:
                raise EngineBusy("会议录音或语音准备正在进行，请结束后再更改模型。")
            if self._selected == SHERPA and self._manager:
                self.release()
            yield
            if self._selected == SHERPA:
                self._failure = self._notice = ""

    def select(self, name: str, *, require_idle=False):
        if not supports_engine(name):
            raise EngineError("不支持的语音引擎。")
        with self._lock:
            if self._closed:
                raise EngineBusy("语音服务正在关闭。")
            if self._active:
                if require_idle:
                    raise EngineBusy("会议录音正在进行，请结束后再启用模型。")
                self._pending = name if name != self.capture_engine else None
                return self.status()
            if self._loading:
                raise EngineBusy("正在准备语音模型，请稍后切换。")
            if name == self._selected and self._ready():
                self._pending = None
                self._persist(name)
                self._arm()
                return self.status()
            self._begin(name, persist=True, background=False)
        self._load(name, persist=True)
        with self._lock:
            if self._notice or self._failure:
                raise EngineError(self._notice or self._failure)
            return self.status()

    def _ready(self):
        return bool(self._manager and self._manager.status()["process_ready"])

    def prepare(self):
        with self._lock:
            if self._closed:
                raise EngineBusy("语音服务正在关闭。")
            if not self._loading and not self._ready():
                self._begin(self._selected, persist=False)
            else:
                self._arm()
            return self.status()

    def _begin(self, name, *, persist, background=True):
        self._pending = None
        self._loading = name
        self._notice = self._failure = ""
        self._finished.clear()
        self._disarm()
        self._released = False
        if background:
            task = threading.Thread(target=self._load, args=(name, persist), name="asr-prepare", daemon=True)
            task.start()

    def _load(self, name, persist):
        with self._operation:
            try:
                self._replace(name, persist)
            except Exception as exc:
                error = str(exc) if isinstance(exc, EngineError) else "无法加载本地语音模型，请检查组件后重试。"
                _log.warning("asr.engine.load_failed", engine=name, error_class=type(exc).__name__)
                with self._lock:
                    if name == self._selected:
                        self._failure = error
                    else:
                        self._notice = error + " 已保留原引擎配置。"
            finally:
                with self._lock:
                    self._loading = None
                    self._finished.set()
                    if self._pending and not self._active and not self._closed:
                        self._begin(self._pending, persist=True)
                    else:
                        self._arm()

    def _replace(self, name, persist):
        with self._lock:
            if self._closed:
                return
            if self._manager:
                self._stop()
        spec = self._registry(name)
        spec.verify(self._data_dir)
        manager = self._factory(spec)
        try:
            with self._lock:
                if self._closed:
                    return
                self._manager = manager
            manager.start()
            if not manager.wait_process_ready(55.0):
                raise EngineError("语音模型启动超时或进程异常，请检查安装后重试。")
            with self._lock:
                if persist:
                    self._persist(name)
                self._selected = name
        except BaseException:
            with self._lock:
                self._stop()
            raise

    def wait_ready(self, timeout: float, cancelled: threading.Event):
        deadline = time.monotonic() + timeout
        self.prepare()
        while not cancelled.is_set():
            if self._finished.wait(max(0.0, min(0.1, deadline - time.monotonic()))):
                with self._lock:
                    return self._manager if not self._closed and self._ready() else None
            if time.monotonic() >= deadline:
                break
        return None

    def resident(self):
        with self._lock:
            return self._manager.status() if self._manager else {}

    def status(self):
        with self._lock:
            resident = self.resident()
            name = self.capture_engine
            try:
                if self._registry is not self._default_registry:
                    spec = self._registry(name)
                    version, missing = spec.model_version, spec.missing()
                else:
                    version, missing = get_asr_engine(name).health(self._data_dir)
            except EngineError as exc:
                version, missing = None, str(exc)
            running = bool(resident.get("process_running"))
            ready = bool(resident.get("process_ready"))
            failure = self._failure or missing
            if self._manager and not ready and not self._loading:
                failure = failure or "语音进程已中断，请重新准备。"
            state = "preparing" if self._loading else "ready" if ready else "failed" if failure else "idle_unloaded"
            message = self._notice or failure or {
                "ready": "语音识别已就绪", "preparing": "正在加载语音模型",
                "idle_unloaded": "已释放语音模型" if self._released else "准备会议时自动加载",
            }.get(state, "")
            if self._pending:
                message = "本场引擎已锁定，切换将在下一场生效。"
            process = next((s for s in resident.get("workers", []) if s["process_ready"]), {})
            return {
                "requested_engine": name, "actual_engine": name if state == "ready" else None,
                # Distinct browser capture leases need per-track tracing and two local workers.
                "browser_dual_track": name == SHERPA and resident.get("max_worker_count", 2) >= 2,
                "model_version": version, "pending_engine": self._pending, "status": state,
                "pid": resident.get("pid") if running else None, "process_running": running,
                "active_sessions": self._active, "released": self._released, "idle_seconds": self._idle,
                "fallback_reason": self._notice or failure or None, "message": message,
                **{k: process[k] for k in ("torch_loaded", "funasr_loaded") if k in process},
            }
