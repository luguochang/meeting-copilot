"""Two local streaming installations, pinned to complete model inventories."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..runtime_paths import sherpa_xasr_paths as sherpa_xasr_paths

from .model_verification import (
    FUNASR_ONLINE_FILES as FUNASR_ONLINE_FILES,
    SHERPA_XASR_FILES as SHERPA_XASR_FILES,
    verify_model,
)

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

    launch: Callable[[EngineSpec], tuple[list[str], dict[str, str]]] | None = None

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
        if self.launch is None:
            raise EngineError("语音运行环境缺少启动配置。")
        return self.launch(self)


def engine_spec(name: str, data_dir: Path | None = None) -> EngineSpec:
    """Compatibility entry point for model verification and installation tools."""
    from .registry import get_asr_engine

    return get_asr_engine(name).prepare(data_dir)
