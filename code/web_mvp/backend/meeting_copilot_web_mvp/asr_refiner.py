"""Compatibility exports. Optional FunASR and the shared resident wire protocol. No model loads at import."""
from ._compat_exports import expose
from .asr.adapters.funasr_legacy import (
    offline_config as _offline_config,
    generation as _generation,
    offline_start as _offline_start,
    inference as _inference,
    leases as _leases,
    offline_io as _offline_io,
    offline_worker as _offline_worker,
    pool as _pool,
    refinement as _refinement,
)

expose(
    __name__,
    _offline_config, _generation, _offline_start, _inference, _leases, _offline_io, _offline_worker,
    _pool, _refinement,
)
