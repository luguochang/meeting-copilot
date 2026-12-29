"""Explicit compatibility choice. PyTorch runs only in a separate worker."""
from __future__ import annotations

import os

from ....runtime_paths import ASR_RUNTIME_DIR, DEFAULT_WEB_MODEL_ROOT
from ...engine_registry import FUNASR, FUNASR_ONLINE_FILES, EngineError, EngineSpec
from ...runtime_config import _funasr_process_environment, _funasr_worker_command, _resolve_funasr_runtime


def _funasr_config():
    env = dict(os.environ)
    if not env.get("MEETING_COPILOT_RUNTIME_MANIFEST"):
        env.setdefault("MEETING_COPILOT_FUNASR_MODEL_DIR", str(DEFAULT_WEB_MODEL_ROOT / "online"))
    runtime = _resolve_funasr_runtime(env)
    if runtime.errors or runtime.engine != "pytorch" or not all((runtime.python, runtime.worker, runtime.model)):
        raise EngineError("FunASR PyTorch 运行时配置无效，请检查本地安装。")
    return runtime


def _launch(spec: EngineSpec):
    runtime = _funasr_config()
    if (runtime.python, runtime.worker, runtime.model) != (spec.python, spec.worker, spec.model):
        raise EngineError("模型配置已变更，请重新准备。")
    command = _funasr_worker_command(runtime=runtime)
    if spec.worker == ASR_RUNTIME_DIR / "scripts" / "funasr_stream_worker.py":
        command[1] = str(spec.worker.with_name("funasr_ordered_stream_worker.py"))
    return command, _funasr_process_environment(runtime)


class LegacyFunAsr:
    engine_id = FUNASR
    display_name = "FunASR PyTorch"

    def prepare(self, data_dir=None) -> EngineSpec:
        runtime = _funasr_config()
        return EngineSpec(FUNASR, "funasr_realtime", "paraformer-online-pytorch-4fdfb48e",
                          runtime.python, runtime.worker, runtime.model, FUNASR_ONLINE_FILES,
                          supports_punctuation=False, supports_hotwords=True, supports_draft_replace=False,
                          launch=_launch)

    def health(self, data_dir=None) -> tuple[str, str]:
        spec = self.prepare(data_dir)
        return spec.model_version, spec.missing()

    def create_stream_session(self, session_id: str):
        from ...sidecar_manager import _maybe_funasr_sidecar

        return _maybe_funasr_sidecar(session_id)

    def transcribe_file(self, audio_path, timeout, *, normalize, preserve_preprocessed, data_dir):
        from ....batch_transcribe import _transcribe_legacy_file

        return _transcribe_legacy_file(audio_path, timeout, preserve_preprocessed)
