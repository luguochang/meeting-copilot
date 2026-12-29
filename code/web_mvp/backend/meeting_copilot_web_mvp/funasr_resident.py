"""Compatibility exports. Optional FunASR and the shared resident wire protocol. No model loads at import."""
from ._compat_exports import expose
from .asr.adapters.funasr_legacy import (
    wire as _wire,
    acks as _acks,
    session as _session,
    diagnostics as _diagnostics,
    slot as _slot,
    manager as _manager,
)

expose(
    __name__,
    _wire, _acks, _session, _diagnostics, _slot, _manager,
)
