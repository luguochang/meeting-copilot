"""Default local 960 ms transducer, using the existing isolated CPU worker."""
from __future__ import annotations

import os
from pathlib import Path

from .. import engine_registry as specs
from ..engine_registry import EngineSpec, SHERPA


def _sherpa_env() -> dict[str, str]:
    # In particular, do not inherit provider credentials or the backend's Python path.
    keys = {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "SYSTEMDRIVE",
            "MEETING_COPILOT_SHERPA_TAIL_SECONDS", "NUMBER_OF_PROCESSORS", "LANG", "HOME"}
    return {k: v for k, v in os.environ.items() if k.upper() in keys}


def _launch(spec: EngineSpec):
    return [str(spec.python), "-I", "-B", str(spec.worker), "--model", str(spec.model)], _sherpa_env()


class SherpaXasr:
    engine_id = SHERPA
    display_name = "X-ASR 960ms INT8"

    def prepare(self, data_dir: Path | None = None) -> EngineSpec:
        return EngineSpec(SHERPA, SHERPA, specs.SHERPA_XASR_VERSION, *specs.sherpa_xasr_paths(data_dir),
                          specs.SHERPA_XASR_FILES, supports_punctuation=True, supports_hotwords=False,
                          launch=_launch)

    def health(self, data_dir=None) -> tuple[str, str]:
        spec = self.prepare(data_dir)
        return spec.model_version, spec.missing()

    def create_stream_session(self, session_id: str):
        from ..sidecar_manager import _maybe_sherpa_sidecar

        return _maybe_sherpa_sidecar(session_id)

    def transcribe_file(self, audio_path, timeout, *, normalize, preserve_preprocessed, data_dir):
        from ...services import sherpa_batch_transcribe

        return sherpa_batch_transcribe.transcribe(
            audio_path, timeout, normalize=normalize,
            preserve_preprocessed=preserve_preprocessed, data_dir=data_dir,
        )
