from __future__ import annotations

import hashlib
import json
import re
from typing import Sequence

from .paragraphs import IntelligenceParagraph
from .request import RealtimeIntelligenceRequest
from .rules import (
    COACH_DISCOURSE_MAX_CHARACTERS,
    COACH_DISCOURSE_MAX_GAP_MS,
    COACH_DISCOURSE_MAX_PARAGRAPHS,
    COACH_DISCOURSE_MAX_WINDOW_MS,
)


def _coach_candidate_key(
    event_type: str,
    *,
    paragraphs: Sequence[IntelligenceParagraph],
) -> str:
    canonical = {
        "event_type": event_type,
        "evidence": [
            {
                "id": item.id,
                "revision": item.revision,
                "text": " ".join(item.text.casefold().split()),
            }
            for item in paragraphs
        ],
    }
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"coach-candidate:{event_type}:{digest[:24]}"


def _coach_episode_candidate_key(
    event_type: str,
    *,
    anchor: IntelligenceParagraph,
) -> str:
    """Keep one sustained-discourse episode on the same cooldown identity."""

    canonical = {
        "event_type": event_type,
        "anchor": {
            "id": anchor.id,
            "revision": anchor.revision,
            "text": " ".join(anchor.text.casefold().split()),
            "source_track": anchor.source_track,
            "speaker": anchor.speaker,
        },
    }
    digest = hashlib.sha256(
        json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"coach-candidate:{event_type}:{digest[:24]}"


def _repeated_coach_clause(text: str) -> bool:
    clauses = [
        "".join(part.casefold().split())
        for part in re.split(r"[。！？!?；;，,：:\n]+", text)
        if len("".join(part.split())) >= 6
    ]
    return len(clauses) != len(set(clauses))


def _coach_repetition_touches_fresh(
    paragraphs: Sequence[IntelligenceParagraph],
    *,
    fresh_ids: frozenset[str],
) -> bool:
    occurrences: dict[str, list[str]] = {}
    for paragraph in paragraphs:
        clauses = [
            "".join(part.casefold().split())
            for part in re.split(r"[。！？!?；;，,：:\n]+", paragraph.text)
            if len("".join(part.split())) >= 6
        ]
        for clause in clauses:
            occurrences.setdefault(clause, []).append(paragraph.id)
    return any(
        len(paragraph_ids) >= 2
        and any(paragraph_id in fresh_ids for paragraph_id in paragraph_ids)
        for paragraph_ids in occurrences.values()
    )


def _audible_paragraphs(request):
    audible_new = tuple(
        item
        for item in request.new_paragraphs
        if item.source_track in {"system_audio", "microphone"}
    )
    return audible_new

def _recent_coach_discourse_window(
    request: RealtimeIntelligenceRequest,
) -> tuple[IntelligenceParagraph, ...]:
    """Return the bounded continuous tail ending in fresh audible evidence."""

    audible_new = _audible_paragraphs(request)
    if not audible_new:
        return ()
    anchor = audible_new[-1]
    ordered = (
        *request.retrieval_paragraphs,
        *request.context_paragraphs,
        *request.new_paragraphs,
    )
    try:
        anchor_index = max(index for index, item in enumerate(ordered) if item.id == anchor.id)
    except ValueError:
        return ()

    reverse_window = [anchor]
    later = anchor
    new_ids = request.writable_paragraph_ids
    normalized_characters = len("".join(anchor.text.split()))
    latest_end_ms = anchor.end_ms if anchor.end_ms is not None else anchor.start_ms
    if anchor.source_track == "system_audio" and not anchor.speaker:
        return (anchor,)
    for earlier in reversed(ordered[:anchor_index]):
        if len(reverse_window) >= COACH_DISCOURSE_MAX_PARAGRAPHS:
            break
        if earlier.source_track != anchor.source_track:
            break
        if earlier.speaker and later.speaker and earlier.speaker != later.speaker:
            break
        crosses_batch = earlier.id not in new_ids or later.id not in new_ids
        if crosses_batch and (
            earlier.start_ms is None
            or earlier.end_ms is None
            or later.start_ms is None
            or later.end_ms is None
        ):
            break
        if earlier.start_ms is not None and later.start_ms is not None:
            if earlier.start_ms > later.start_ms:
                break
        if earlier.end_ms is not None and later.start_ms is not None:
            if later.start_ms - earlier.end_ms > COACH_DISCOURSE_MAX_GAP_MS:
                break
        if latest_end_ms is not None and earlier.start_ms is not None:
            if latest_end_ms - earlier.start_ms > COACH_DISCOURSE_MAX_WINDOW_MS:
                break
        earlier_characters = len("".join(earlier.text.split()))
        if normalized_characters + earlier_characters > COACH_DISCOURSE_MAX_CHARACTERS:
            break
        reverse_window.append(earlier)
        normalized_characters += earlier_characters
        later = earlier

    return tuple(reversed(reverse_window))


def _coach_discourse_duration_ms(
    paragraphs: Sequence[IntelligenceParagraph],
) -> int:
    intervals = sorted(
        (int(item.start_ms), int(item.end_ms))
        for item in paragraphs
        if item.start_ms is not None and item.end_ms is not None
    )
    if not intervals:
        return 0
    duration_ms = 0
    active_start, active_end = intervals[0]
    for start_ms, end_ms in intervals[1:]:
        if start_ms <= active_end:
            active_end = max(active_end, end_ms)
            continue
        duration_ms += max(0, active_end - active_start)
        active_start, active_end = start_ms, end_ms
    return duration_ms + max(0, active_end - active_start)


def _communication_clarity_explicit_risk(text: str) -> bool:
    normalized = text.casefold()
    return bool(
        re.search(
            r"(?:继续|再|又|先).{0,12}(?:补充|重复).{0,12}(?:背景|旁支|来龙去脉)"
            r"|(?:结论|下一步).{0,16}(?:稍后|后面|暂时|以后|再说|先放|放到|放在)"
            r"|(?:先不|暂不|还不).{0,8}(?:下|给|说)?结论"
            r"|(?:没有|还没有|还没|仍然没有|仍未|尚未|未能).{0,24}(?:结论|收束|重点|下一步)"
            r"|(?:失焦|跑题|几个旁支|没有收束|反复表达|重复背景|结论稍后)",
            normalized,
        )
    )


def _communication_clarity_is_closed(text: str) -> bool:
    """Recognize a structured conclusion and next step, not keyword presence."""

    normalized = text.casefold()
    if _communication_clarity_explicit_risk(normalized):
        return False
    has_conclusion = bool(
        re.search(
            r"(?:结论|最终结论|决定|最终决定)(?:是|为|：|:)"
            r"|(?:这就是|以上就是).{0,12}(?:本轮|这轮|当前)?.{0,8}结论",
            normalized,
        )
    )
    has_next_step = bool(
        re.search(
            r"(?:下一步|接下来)(?:是|为|：|:|分|由)"
            r"|(?:负责人|责任人)(?:是|为|：|:)"
            r"|(?:由|请|让).{1,20}(?:负责|跟进|完成)",
            normalized,
        )
    )
    return has_conclusion and has_next_step


def _clarity_risks(new_ids, window, normalized):
    fresh_risk = any(
        item.id in new_ids and _communication_clarity_explicit_risk(item.text)
        for item in window
    )
    long_enough = (
        _coach_discourse_duration_ms(window) >= 45_000
        or len("".join(normalized.split())) >= 120
    )
    return fresh_risk, long_enough


def _clarity_evidence(window, new_ids, fresh):
    prior = tuple(item for item in window if item.id not in new_ids)
    if prior:
        risk_prior = tuple(
            item for item in prior if _communication_clarity_explicit_risk(item.text)
        )
        evidence = ((risk_prior or prior)[-1], fresh[-1])
        risk_window = tuple(
            item for item in window if _communication_clarity_explicit_risk(item.text)
        )
        key_paragraphs = ((risk_window or window)[0],)
    else:
        evidence = window
        key_paragraphs = evidence
    return evidence, key_paragraphs

def _coach_clarity_candidate_specs(
    request: RealtimeIntelligenceRequest,
) -> tuple[
    tuple[
        str,
        str,
        tuple[IntelligenceParagraph, ...],
        tuple[IntelligenceParagraph, ...],
    ],
    ...,
]:
    """Build risk-gated clarity candidates across adjacent ASR batches."""

    window = _recent_coach_discourse_window(request)
    if not window:
        return ()
    text = " ".join(item.text for item in window)
    normalized = text.casefold()
    new_ids = request.writable_paragraph_ids
    repeated = _coach_repetition_touches_fresh(window, fresh_ids=new_ids)
    explicit_risk = _communication_clarity_explicit_risk(normalized)
    fresh_risk, long_enough = _clarity_risks(new_ids, window, normalized)
    if _communication_clarity_is_closed(normalized):
        return ()
    if not repeated and not (long_enough and explicit_risk and fresh_risk):
        return ()

    fresh = tuple(item for item in window if item.id in new_ids)
    if not fresh:
        return ()
    evidence, key_paragraphs = _clarity_evidence(window, new_ids, fresh)

    specs: list[
        tuple[
            str,
            str,
            tuple[IntelligenceParagraph, ...],
            tuple[IntelligenceParagraph, ...],
        ]
    ] = []
    if repeated:
        specs.append(
            (
                "repetition",
                "连续原话出现重复表达，需要判断是否仍值得立刻收束。",
                evidence,
                key_paragraphs,
            )
        )
    elif long_enough and explicit_risk and fresh_risk:
        specs.append(
            (
                "monologue_duration",
                "连续表达较长且仍有未收束信号，需要检查是否应当介入。",
                evidence,
                key_paragraphs,
            )
        )
    return tuple(specs)
