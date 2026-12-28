"""Two local streaming installations, pinned to complete model inventories."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from ..runtime_paths import ASR_RUNTIME_DIR, DEFAULT_WEB_MODEL_ROOT, sherpa_xasr_paths
from .model_verification import FUNASR_ONLINE_FILES, SHERPA_XASR_FILES, verify_model
from .runtime_config import _funasr_process_environment, _funasr_worker_command, _resolve_funasr_runtime

SHERPA = "sherpa_xasr_960"
SHERPA_XASR_VERSION = "x-asr-960ms-int8-2026-06-05"
FUNASR = "funasr_pytorch"
ENGINES = (SHERPA, FUNASR)


def legacy_funasr_visible(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return env.get("MEETING_COPILOT_ENABLE_LEGACY_FUNASR") == "1"


class EngineError(RuntimeError):
    """A safe message to display in the local workbench."""


@dataclass(frozen=True)
class EngineSpec:
    name: str
    provider: str
    model_version: str
    python: Path
    worker: Path
    model: Path
    files: dict[str, str]
    supports_punctuation: bool
    supports_hotwords: bool
    supports_boundary_ack: bool = True
    supports_draft_replace: bool = True

    def missing(self) -> str:
        if not self.python.is_file() or not self.worker.is_file():
            return f"{self.name} 运行环境缺失，请安装对应语音组件。"
        for filename in self.files:
            if not (self.model / filename).is_file():
                return f"{self.name} 模型缺少 {filename}，请补齐模型或切换引擎。"
        return ""

    def verify(self, data_dir: Path) -> None:
        problem = self.missing()
        if problem:
            raise EngineError(problem)
        errors = verify_model(self.model, self.files, data_dir)
        if errors:
            raise EngineError(f"{self.name} 模型完整性校验失败，请重新安装模型。")

    def command(self):
        if self.name == SHERPA:
            return [str(self.python), "-I", "-B", str(self.worker), "--model", str(self.model)], _sherpa_env()
        runtime = _funasr_config()
        if (runtime.python, runtime.worker, runtime.model) != (self.python, self.worker, self.model):
            raise EngineError("模型配置已变更，请重新准备。")
        command = _funasr_worker_command(runtime=runtime)
        if self.worker == ASR_RUNTIME_DIR / "scripts" / "funasr_stream_worker.py":
            command[1] = str(self.worker.with_name("funasr_ordered_stream_worker.py"))
        return command, _funasr_process_environment(runtime)


def _sherpa_env() -> dict[str, str]:
    # In particular, do not inherit provider credentials or the backend's Python path.
    keys = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "SYSTEMDRIVE",
            "MEETING_COPILOT_SHERPA_TAIL_SECONDS", "NUMBER_OF_PROCESSORS", "LANG", "HOME"}
    return {k: v for k, v in os.environ.items() if k.upper() in keys}


def _funasr_config():
    env = dict(os.environ)
    if not env.get("MEETING_COPILOT_RUNTIME_MANIFEST"):
        env.setdefault("MEETING_COPILOT_FUNASR_MODEL_DIR", str(DEFAULT_WEB_MODEL_ROOT / "online"))
    runtime = _resolve_funasr_runtime(env)
    if runtime.errors or runtime.engine != "pytorch" or not all((runtime.python, runtime.worker, runtime.model)):
        raise EngineError("FunASR PyTorch 运行时配置无效，请检查本地安装。")
    return runtime


def engine_spec(name: str, data_dir: Path | None = None) -> EngineSpec:
    if name == SHERPA:
        return EngineSpec(name, SHERPA, SHERPA_XASR_VERSION, *sherpa_xasr_paths(data_dir),
                          SHERPA_XASR_FILES, supports_punctuation=True, supports_hotwords=False)
    if name == FUNASR:
        runtime = _funasr_config()
        return EngineSpec(name, "funasr_realtime", "paraformer-online-pytorch-4fdfb48e",
                          runtime.python, runtime.worker, runtime.model, FUNASR_ONLINE_FILES,
                          supports_punctuation=False, supports_hotwords=True, supports_draft_replace=False)
    raise EngineError("不支持的实时语音引擎，请重新选择。")
