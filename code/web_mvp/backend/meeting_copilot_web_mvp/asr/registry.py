"""Thread-safe discovery. The optional engine is resolved only on explicit selection."""
from __future__ import annotations

from functools import lru_cache
from threading import RLock

from .adapters.sherpa_xasr import SherpaXasr
from .engine_registry import EngineError, FUNASR, SHERPA
from .protocol import AsrEngineProtocol

_lock = RLock()
_engines: dict[str, AsrEngineProtocol] = {SHERPA: SherpaXasr()}


def register_asr_engine(engine: AsrEngineProtocol) -> None:
    """Register once at application startup. Built-ins cannot be shadowed."""
    if not isinstance(engine, AsrEngineProtocol):
        raise TypeError("Expected an AsrEngineProtocol implementation")
    name = engine.engine_id
    if not isinstance(name, str) or not name.strip() or name != name.strip() or not engine.display_name:
        raise ValueError("Invalid speech engine metadata")
    with _lock:
        if name in _engines or name == FUNASR:
            raise ValueError(f"Speech engine already registered: {name}")
        _engines[name] = engine


def unregister_asr_engine(engine_id: str) -> None:
    """Remove a custom strategy after its sessions have ended."""
    if engine_id in (SHERPA, FUNASR):
        raise ValueError("Cannot remove a built-in engine")
    with _lock:
        del _engines[engine_id]


@lru_cache(maxsize=1)
def _optional_funasr() -> AsrEngineProtocol:
    from .adapters.funasr_legacy.engine import LegacyFunAsr

    return LegacyFunAsr()


def get_asr_engine(engine_id: str = SHERPA) -> AsrEngineProtocol:
    if engine_id == FUNASR:
        return _optional_funasr()
    with _lock:
        engine = _engines.get(engine_id)
    if engine is None:
        raise EngineError("不支持的实时语音引擎，请重新选择。")
    return engine


def list_asr_engines(*, include_legacy: bool = False) -> tuple[AsrEngineProtocol, ...]:
    with _lock:
        current = tuple(_engines.values())
    return (*current, _optional_funasr()) if include_legacy else current


def supports_engine(engine_id: str) -> bool:
    with _lock:
        return engine_id == FUNASR or engine_id in _engines
