"""Support historic module imports, including replacements installed by embedders."""
from __future__ import annotations

import sys
from types import ModuleType


class _Facade(ModuleType):
    """Expose live module state without copying singleton handles at import time."""

    def __getattr__(self, name):
        sources = self.__dict__.get("_sources", {}).get(name)
        if not sources:
            raise AttributeError(name)
        return getattr(sources[0], name)

    def __dir__(self):
        return sorted(set(super().__dir__()) | self._sources.keys())

    def __setattr__(self, name, value):
        sources = self.__dict__.get("_sources", {}).get(name)
        if not sources:
            return super().__setattr__(name, value)
        for source in sources:
            setattr(source, name, value)


def expose(name: str, *parts: ModuleType) -> None:
    """Maintain one identity for a symbol imported into several implementation modules."""
    target = sys.modules[name]
    sources: dict[str, list[ModuleType]] = {}
    for part in parts:
        for key in vars(part):
            if not key.startswith("__") and key != "annotations":
                sources.setdefault(key, []).append(part)
    target._sources = sources
    target.__all__ = [key for key in sources if not key.startswith("_")]
    target.__class__ = _Facade
