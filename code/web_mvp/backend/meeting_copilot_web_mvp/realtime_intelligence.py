"""Compatibility exports. Legacy analysis contracts. The only current realtime copilot is services/copilot_v2_engine.py."""
from ._compat_exports import expose
from .legacy_intelligence import (
    rules as _rules,
    validation as _validation,
    paragraphs as _paragraphs,
    request as _request,
    responses as _responses,
    prompts as _prompts,
    discourse as _discourse,
    signals as _signals,
    candidates as _candidates,
    reflex_evidence as _reflex_evidence,
    reflex as _reflex,
    coach_prompt as _coach_prompt,
    coaching_package as _coaching_package,
    coach_response as _coach_response,
    direct as _direct,
    provenance as _provenance,
    pi_bridge as _pi_bridge,
    timing as _timing,
    routing as _routing,
    run as _run,
    parsing as _parsing,
    claims as _claims,
    claim_scope as _claim_scope,
    grounding as _grounding,
    pi_repairs as _pi_repairs,
)

expose(
    __name__,
    _rules, _validation, _paragraphs, _request, _responses, _prompts, _discourse, _signals, _candidates,
    _reflex_evidence, _reflex, _coach_prompt, _coaching_package, _coach_response, _direct, _provenance,
    _pi_bridge, _timing, _routing, _run, _parsing, _claims, _claim_scope, _grounding, _pi_repairs,
)
