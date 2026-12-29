"""Contracts at the controller, streaming and file import boundaries."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Protocol, TYPE_CHECKING, runtime_checkable

if TYPE_CHECKING:
    from .engine_registry import EngineSpec
    from .protocols import StreamRecognizer


@runtime_checkable
class AsrEngineProtocol(Protocol):
    """An installed strategy. Lookup and health must never start a worker."""

    engine_id: str
    display_name: str

    def prepare(self, data_dir: Path | None = None) -> EngineSpec:
        """Resolve the installation. The controller verifies it before spawning."""
        ...

    def create_stream_session(self, session_id: str) -> StreamRecognizer | None: ...

    def transcribe_file(
        self, audio_path: Path, timeout: int, *, normalize: Callable,
        preserve_preprocessed: bool, data_dir: Path | None,
    ) -> dict[str, Any]: ...

    def health(self, data_dir: Path | None = None) -> tuple[str, str]:
        """Return model version and missing-component message (empty when installed)."""
        ...
