from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence

from meeting_copilot_web_mvp.coach_lifecycle import (
    coach_decision_replaces_prior_intervention,
    is_deep_answer_coach_decision,
)
from meeting_copilot_web_mvp.realtime_intelligence import CoachCandidateEvent, RealtimeIntelligenceRequest
from meeting_copilot_web_mvp.v2_persistence import DEFAULT_EVENT_PAGE_LIMIT

from .coach_constants import _COACH_CANDIDATE_PRIORITIES, COACH_EPISODE_CONTIGUOUS_GAP_MS


def _coach_candidate_payloads(
    detected: tuple[CoachCandidateEvent, ...],
    *,
    request: RealtimeIntelligenceRequest,
    recent_episode_descriptors: Sequence[Mapping[str, Any]] = (),
) -> dict[str, dict[str, Any]]:
    """Attach one cross-event episode identity to every detected candidate.

    The detector intentionally owns event semantics. Cooldown instead follows
    the contiguous discourse episode: source track, speaker, and its earliest
    adjacent paragraph anchor. Event type is excluded so stronger evidence can
    upgrade an episode once without weaker cross-type triggers spending more
    Provider calls.
    """

    paragraphs, paragraphs_by_id = _ordered_coach_paragraphs(request)

    payloads: dict[str, dict[str, Any]] = {}
    for candidate in detected:
        anchor = _coach_episode_anchor(paragraphs_by_id, candidate, request, paragraphs)

        latest = _coach_episode_latest_paragraph(paragraphs, anchor)
        episode_id, episode_anchor_id, episode_anchor_start_ms, episode_anchor_end_ms, speaker_key = _coach_episode_identity(
            anchor, latest, recent_episode_descriptors,
        )
        payloads[candidate.candidate_key] = {
            **candidate.to_dict(),
            "episode_id": episode_id,
            "episode_anchor_id": episode_anchor_id,
            "episode_source_track": anchor.source_track,
            "episode_speaker": anchor.speaker,
            "episode_speaker_key": speaker_key,
            "episode_anchor_start_ms": episode_anchor_start_ms,
            "episode_anchor_end_ms": episode_anchor_end_ms,
            "episode_latest_start_ms": latest.start_ms,
            "episode_latest_end_ms": latest.end_ms,
            "candidate_priority": _COACH_CANDIDATE_PRIORITIES[candidate.event_type],
        }
    return payloads


def _ordered_coach_paragraphs(request):
    paragraphs = []
    seen_ids: set[str] = set()
    for paragraph in (
        *request.retrieval_paragraphs,
        *request.context_paragraphs,
        *request.new_paragraphs,
    ):
        if paragraph.id in seen_ids:
            continue
        seen_ids.add(paragraph.id)
        paragraphs.append(paragraph)
    original_positions = {item.id: index for index, item in enumerate(paragraphs)}
    paragraphs.sort(
        key=lambda item: (
            item.start_ms is None,
            item.start_ms if item.start_ms is not None else 0,
            item.end_ms if item.end_ms is not None else 0,
            original_positions[item.id],
        )
    )
    paragraphs_by_id = {item.id: item for item in paragraphs}
    return paragraphs, paragraphs_by_id


def _coach_episode_anchor(paragraphs_by_id, candidate, request, paragraphs):
    evidence = [
        paragraphs_by_id[segment_id]
        for segment_id in candidate.evidence_segment_ids
        if segment_id in paragraphs_by_id
    ]
    anchor = evidence[0] if evidence else request.new_paragraphs[0]
    try:
        anchor_index = next(
            index for index, item in enumerate(paragraphs) if item.id == anchor.id
        )
    except StopIteration:  # pragma: no cover - request validation keeps this unreachable
        anchor_index = 0
    for previous in reversed(paragraphs[:anchor_index]):
        if previous.source_track != anchor.source_track:
            break
        if (previous.speaker or "").casefold() != (anchor.speaker or "").casefold():
            break
        if previous.end_ms is None or anchor.start_ms is None:
            break
        if anchor.start_ms - previous.end_ms > COACH_EPISODE_CONTIGUOUS_GAP_MS:
            break
        anchor = previous
    return anchor


def _coach_episode_latest_paragraph(paragraphs, anchor):
    anchor_position = next(
        (
            index
            for index, item in enumerate(paragraphs)
            if item.id == anchor.id
        ),
        0,
    )
    latest = anchor
    for following in paragraphs[anchor_position + 1 :]:
        if following.source_track != anchor.source_track:
            break
        if (following.speaker or "").casefold() != (anchor.speaker or "").casefold():
            break
        if latest.end_ms is None or following.start_ms is None:
            break
        if latest.start_ms is not None and following.start_ms < latest.start_ms:
            break
        if following.start_ms - latest.end_ms > COACH_EPISODE_CONTIGUOUS_GAP_MS:
            break
        latest = following
    return latest


def _inherit_contiguous_coach_episode(
    speaker_key, anchor, latest, recent_episode_descriptors, episode_id, episode_anchor_id,
    episode_anchor_start_ms, episode_anchor_end_ms,
):
    # The visible request may have rolled its original anchor out of both
    # context and retrieval. Inherit only a recently attempted lineage
    # whose physical track, known speaker and time interval are adjacent.
    if (
        speaker_key
        and anchor.start_ms is not None
        and latest.end_ms is not None
    ):
        for recent in recent_episode_descriptors:
            if str(recent.get("episode_source_track") or "") != anchor.source_track:
                continue
            if str(recent.get("episode_speaker_key") or "") != speaker_key:
                continue
            try:
                recent_start_ms = int(recent["episode_anchor_start_ms"])
                recent_end_ms = int(recent["episode_latest_end_ms"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if recent_end_ms < int(anchor.start_ms):
                gap_ms = int(anchor.start_ms) - recent_end_ms
            elif int(latest.end_ms) < recent_start_ms:
                gap_ms = recent_start_ms - int(latest.end_ms)
            else:
                gap_ms = 0
            inherited_episode_id = str(recent.get("episode_id") or "").strip()
            inherited_anchor_id = str(
                recent.get("episode_anchor_id") or ""
            ).strip()
            if (
                gap_ms <= COACH_EPISODE_CONTIGUOUS_GAP_MS
                and inherited_episode_id
                and inherited_anchor_id
            ):
                episode_id = inherited_episode_id
                episode_anchor_id = inherited_anchor_id
                episode_anchor_start_ms = recent_start_ms
                raw_anchor_end_ms = recent.get("episode_anchor_end_ms")
                episode_anchor_end_ms = (
                    int(raw_anchor_end_ms)
                    if raw_anchor_end_ms is not None
                    else recent_start_ms
                )
                break
    return episode_id, episode_anchor_id, episode_anchor_start_ms, episode_anchor_end_ms


def _coach_episode_identity(anchor, latest, recent_episode_descriptors):
    canonical_episode = {
        "anchor_id": anchor.id,
        "source_track": anchor.source_track,
        "speaker": (anchor.speaker or "").casefold(),
    }
    digest = hashlib.sha256(
        json.dumps(
            canonical_episode,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    episode_id = f"coach-episode:{digest[:24]}"
    episode_anchor_id = anchor.id
    episode_anchor_start_ms = anchor.start_ms
    episode_anchor_end_ms = anchor.end_ms
    speaker_key = (
        hashlib.sha256(
            " ".join(str(anchor.speaker or "").split()).casefold().encode("utf-8")
        ).hexdigest()[:24]
        if str(anchor.speaker or "").strip()
        else ""
    )
    episode_id, episode_anchor_id, episode_anchor_start_ms, episode_anchor_end_ms = _inherit_contiguous_coach_episode(
        speaker_key, anchor, latest, recent_episode_descriptors, episode_id, episode_anchor_id,
        episode_anchor_start_ms, episode_anchor_end_ms,
    )
    return episode_id, episode_anchor_id, episode_anchor_start_ms, episode_anchor_end_ms, speaker_key


def _latest_active_pi_coach_intervention(
    persistence: Any,
    meeting_id: str,
    *,
    now_ms: int,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return the latest still-active Pi episode for lifecycle reconciliation.

    Coach events are append-only. Only a new intervention or an explicit
    lifecycle transition changes the current card; ordinary silence or a
    failed Provider turn leaves the last useful card active. Keeping this lookup in
    the host avoids teaching the generic candidate detector to spend a costly
    Provider turn for every ordinary resolution sentence.  A deterministic
    local fallback is included only when it was produced *after* a real Pi
    attempt; a pre-provider local reflex remains a separate fast-path hint and
    must not become a fake Pi lifecycle item.
    """

    if persistence is None:
        return None
    try:
        events = persistence.list_events(str(meeting_id), limit=DEFAULT_EVENT_PAGE_LIMIT)
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    normalized_now_ms = max(0, int(now_ms))
    for event in reversed(events):
        if not isinstance(event, Mapping) or event.get("type") != "meeting.intelligence.applied":
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        decision = payload.get("coach_decision")
        if not isinstance(decision, Mapping):
            # Semantic-only historical events do not establish coach
            # lifecycle state; continue until a provenance decision is found.
            continue
        if not coach_decision_replaces_prior_intervention(payload, decision):
            continue
        decision_origin, decision_runtime, is_pi_intervention, is_pi_timeout_fallback = _coach_decision_runtime_identity(
            decision,
        )
        if (
            str(decision.get("status") or "") != "intervention"
            or not (is_pi_intervention or is_pi_timeout_fallback)
            or str(decision.get("lifecycle_action") or "") != "retain"
            or decision.get("superseded_by") is not None
        ):
            return None
        # Deep coaching belongs to one committed Fast Answer. A later
        # transcript turn may share generic words such as "threshold" or
        # "monitoring" without answering that card, especially on the other
        # audio track. Keep it visible until the current Answer changes instead
        # of exposing it to the realtime-card lifecycle matcher.
        if is_deep_answer_coach_decision(decision):
            return None
        return _active_coach_card(
            payload, decision_origin, decision_runtime, decision, normalized_now_ms,
        )
    return None


def _coach_decision_runtime_identity(decision):
    decision_origin = str(decision.get("origin") or "").strip()
    decision_runtime = str(decision.get("runtime_used") or "").strip()
    is_pi_intervention = (
        decision_origin == "pi"
        and decision_runtime == "pi"
        and decision.get("pi_provider_attempted") is True
    )
    is_pi_timeout_fallback = (
        decision_origin == "local_reflex"
        and decision_runtime == "local_reflex"
        and decision.get("runtime_requested") == "pi"
        and decision.get("pi_provider_attempted") is True
        and str(decision.get("fallback_reason") or "").strip()
        and str(decision.get("status_reason") or "").startswith(
            "provider_timeout_local_reflex"
        )
    )
    return decision_origin, decision_runtime, is_pi_intervention, is_pi_timeout_fallback


def _active_coach_card(payload, decision_origin, decision_runtime, decision, normalized_now_ms):
    intervention = payload.get("coach_intervention")
    if not isinstance(intervention, Mapping):
        return None
    intervention_origin = str(intervention.get("origin") or "").strip()
    intervention_runtime = str(intervention.get("runtime_used") or "").strip()
    if (
        intervention_origin != decision_origin
        or intervention_runtime != decision_runtime
        or intervention.get("pi_provider_attempted") is not True
        or str(intervention.get("status") or "") != "intervention"
        or str(intervention.get("lifecycle_action") or "") != "retain"
        or intervention.get("superseded_by") is not None
    ):
        return None
    valid_until_raw = decision.get("valid_until_ms")
    try:
        valid_until_ms = int(valid_until_raw) if valid_until_raw is not None else None
    except (TypeError, ValueError, OverflowError):
        valid_until_ms = None
    if (
        valid_until_ms is not None
        and valid_until_ms <= normalized_now_ms
        and not is_deep_answer_coach_decision(decision)
    ):
        return None
    return dict(decision), dict(intervention)
