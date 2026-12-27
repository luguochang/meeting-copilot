from __future__ import annotations

import re
from typing import Any, Mapping

from meeting_copilot_web_mvp import asr_refiner


def _snapshot_with_owned_asr_draft(
    snapshot: Mapping[str, Any],
    *,
    meeting_id: str,
    live_record: Mapping[str, Any] | None,
    persistence: Any,
) -> dict[str, Any]:
    """Hydrate a bounded preview; this read never commits text or admits jobs."""
    projected = dict(snapshot)
    runtime = dict(projected.get("runtime") or {})
    record = live_record if live_record and live_record.get("session_id") == meeting_id else {}
    ended = runtime.get("phase") == "ended"
    raw_events = record.get("events") or []
    events = raw_events[-512:] if isinstance(raw_events, list) else []
    candidates = _owned_draft_candidates(events, persistence, meeting_id, record, ended)
    draft = candidates[0] if candidates else None
    projected["active_partial"] = draft
    statuses = [str(s.get("correction_status") or "pending") for s in projected.get("segments") or []]
    failed_draft = next((d for d in candidates if d["refinement_status"] in {
        "failed", "unavailable", "invalid_audio", "rejected_short_text", "empty", "bypassed",
    }), None)
    unrefined_online_final = next((event for event in reversed(events)
        if isinstance(event, Mapping) and event.get("event_type") == "transcript_final"
        and isinstance(event.get("payload"), Mapping)
        and event["payload"].get("final_source") == "local_realtime_online_final"
        and ((event["payload"].get("refinement_status") == "failed"
            and event["payload"].get("refinement_reason") in asr_refiner.ONLINE_FINAL_RESOURCE_GUARD_ERRORS)
            or (event["payload"].get("refinement_status") == "unavailable"
                and event["payload"].get("refinement_reason") == asr_refiner.WARMING_REFINEMENT_REASON))), None)
    backfill = record.get("transcript_backfill") or {}
    backfill_failed = isinstance(backfill, Mapping) and backfill.get("status") == "failed" and not statuses
    indicator = _owned_draft_indicator(draft, ended, failed_draft, backfill_failed, unrefined_online_final, statuses)
    ai = dict(runtime.get("ai") or {})
    capabilities = dict(ai.get("capabilities") or {})
    capabilities["transcript"] = indicator
    ai["capabilities"] = capabilities
    runtime["ai"] = ai
    projected["runtime"] = runtime
    return projected


def _owned_draft_indicator(draft, ended, failed_draft, backfill_failed, unrefined_online_final, statuses):
    if draft is not None and ended:
        indicator = {"state": "paused", "label": "本次识别已结束，草稿待处理",
                     "detail": "草稿未成为正式文字，不会用于实时教练；原录音和草稿可保留后继续处理。"}
    elif failed_draft is not None or backfill_failed:
        code = (failed_draft["refinement_reason"] or "asr_refinement_unavailable") if failed_draft else "asr_backfill_failed"
        indicator = {"state": "paused", "label": "识别精修受阻，草稿已保留" if draft else "识别精修受阻",
                     "detail": "本场尚未完成精修；非正式草稿不会用于教练。可保留录音，检查精修组件后明确恢复。",
                     "error_class": code}
        if code == "offline_worker_warming_up":
            indicator.update(state="busy", label="精修模型加载中，草稿已保留",
                             detail="本场精修模型仍在加载；草稿未成为正式文字，请等待本次加载结果。")
        elif code == "offline_worker_prewarm_required":
            indicator.update(label="精修待预热，草稿已保留",
                             detail="本场精修尚未就绪；保留非正式草稿，可明确预热后恢复。")
        elif code == "offline_request_deadline_expired":
            indicator.update(label="本轮精修已过期，草稿已保留",
                             detail="本轮精修等待已过期；不能据此判断组件故障，草稿仍未成为正式文字。")
    elif unrefined_online_final is not None and statuses:
        # Historical source metadata describes this saved utterance, not the
        # current readiness of the shared model (reported by ASR runtime).
        indicator = {"state": "active", "label": "在线正文已保存，精修未完成",
                     "detail": "已闭合的在线识别原文已保存；离线精修未完成，AI校对和教练可继续使用原文。",
                      "error_class": unrefined_online_final["payload"]["refinement_reason"]}
    elif any(status in {"pending", "processing"} for status in statuses):
        indicator = {"state": "busy", "label": "原文已保存，AI 校对中", "reason": "asr_original_saved"}
    elif "failed_preserved_original" in statuses:
        indicator = {"state": "paused", "label": "部分保留识别原文", "reason": "asr_original_saved"}
    elif draft is not None:
        indicator = {"state": "busy", "label": "识别草稿待确认", "reason": "asr_partial_received",
                     "detail": "已保留本场非正式识别草稿；完整封句及精修前不会用于实时教练。"}
    elif statuses:
        indicator = {"state": "active", "label": "精修已稳定"}
    else:
        indicator = {"state": "idle", "label": "本次识别已结束，无正式文字" if ended else "等待正式文字"}
    return indicator


def _draft_already_committed(persistence, meeting_id, segment_id, track, start, end):
    # Exact canonical lookup also covers a segment outside the requested
    # transcript page. A later tail extending its span is still a preview.
    try:
        committed = persistence.get_transcript_segment(meeting_id, segment_id)
    except KeyError:
        committed = None
    return committed is not None and (
        committed.get("source_track") in {None, track}
        and int(committed.get("started_at_ms") or 0) <= start
        and int(committed.get("ended_at_ms") or 0) >= end
    )


def _owned_draft_candidates(events, persistence, meeting_id, record, ended):

    def integer(value: Any) -> int | None:
        return value if type(value) is int and 0 <= value <= 9_007_199_254_740_991 else None

    def public_code(value: Any) -> str | None:
        return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value) else None

    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, Any, Any]] = set()
    for event in reversed(events):
        if not isinstance(event, Mapping) or event.get("event_type") != "transcript_partial":
            continue
        payload = event.get("payload")
        if not isinstance(payload, Mapping):
            continue
        segment_id, text = payload.get("segment_id"), payload.get("text")
        start, end = integer(payload.get("start_ms")), integer(payload.get("end_ms"))
        track, epoch = payload.get("source_track"), payload.get("capture_epoch")
        if (
            not isinstance(segment_id, str) or not 0 < len(segment_id) <= 256
            or not isinstance(text, str) or not text.strip()
            or payload.get("authoritative") is True or payload.get("is_final") is True
            or start is None or end is None or end <= start
            or track not in {None, "microphone", "system_audio", "uploaded_file"}
            or (epoch is not None and integer(epoch) is None)
        ):
            continue
        key = (segment_id, track, epoch)
        if key in seen:
            continue
        seen.add(key)
        if _draft_already_committed(persistence, meeting_id, segment_id, track, start, end):
            continue
        text = text.strip()
        candidates.append({
            "meeting_id": meeting_id,
            "segment_id": segment_id,
            "source_event_id": str(event.get("id") or f"transcript_partial:{segment_id}")[:512],
            "source_track": track,
            "capture_epoch": epoch,
            "source_event_sequence": integer(event.get("sequence")),
            "started_at_ms": start,
            "ended_at_ms": end,
            "updated_at_ms": integer(record.get("last_activity_at_epoch_ms")) or integer(event.get("at_ms")) or end,
            "revision": integer(payload.get("revision")) or 1,
            "text": text[:4_000],
            "text_truncated": len(text) > 4_000,
            "source_text_characters": len(text),
            "authoritative": False,
            "is_final": False,
            "terminal": ended or payload.get("final_source") == "online_terminal_partial",
            "source": "own_asr_live_record",
            "refinement_status": public_code(payload.get("refinement_status")),
            "refinement_reason": public_code(payload.get("refinement_reason")),
        })
        if len(candidates) == 64:
            break
    return candidates


def _clear_ended_coach_projection(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Clear live coach state after meeting end while retaining audit history."""

    projected = dict(snapshot)
    runtime = dict(projected.get("runtime") or {})
    if runtime.get("phase") != "ended":
        return projected
    ai = dict(runtime.get("ai") or {})
    capabilities = dict(ai.get("capabilities") or {})
    capabilities["proactive_suggestions"] = {
        "state": "idle",
        "label": "Pi 教练已结束",
        "detail": "会中建议已停止，历史建议保留在会议记录中",
        "decision": None,
    }
    ai["capabilities"] = capabilities
    runtime["ai"] = ai
    return {
        **projected,
        "follow_up": None,
        "coach_intervention": None,
        "semantic_follow_up": None,
        "coach_decision": None,
        "runtime": runtime,
    }


def _overlay_realtime_provider_reservation(
    value: Any,
    authoritative: Mapping[str, Any] | None,
) -> Any:
    """Replace an embedded reservation status with the durable read-model state."""

    if not isinstance(value, Mapping) or not isinstance(authoritative, Mapping):
        return value
    embedded = value.get("provider_reservation")
    if not isinstance(embedded, Mapping):
        return value
    embedded_id = str(embedded.get("reservation_id") or "").strip()
    authoritative_id = str(authoritative.get("reservation_id") or "").strip()
    if not embedded_id or embedded_id != authoritative_id:
        return value
    return {
        **dict(value),
        "provider_reservation": {
            **dict(embedded),
            **dict(authoritative),
        },
    }
