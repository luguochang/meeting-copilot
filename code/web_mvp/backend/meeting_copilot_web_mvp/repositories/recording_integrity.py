"""Keep per-connection evidence in the existing immutable seal events.

A later successful export or reconnect must not erase earlier transport gaps.
"""
from __future__ import annotations

from collections import defaultdict
import json


def longest_track_duration_ms(rows):
    """Resume epochs extend a track. Parallel tracks cover the same meeting time."""
    durations = defaultdict(int)
    for row in rows:
        durations[row["track"]] += max(0, int(row["duration_ms"] or 0))
    return max(durations.values(), default=0)


def checked_capture(recording, receipt, aggregate):
    if receipt is None:
        return recording
    total = int(receipt["base_samples"]) + int(receipt["persisted_samples"])
    if total != aggregate["sample_count"] or aggregate["file_size_bytes"] != total * 2:
        raise RuntimeError("recording sample ledger differs from committed chunks")
    return {**recording, "capture_receipt": receipt}


def _track_offsets(chunks):
    counts = defaultdict(int)
    for chunk in chunks:
        if chunk["status"] == "committed":
            counts[(chunk["track"], chunk["epoch"])] += int(chunk["sample_count"])
    offsets = {}
    totals = defaultdict(int)
    for (track, epoch), count in sorted(counts.items()):
        offsets[(track, epoch)] = totals[track]
        totals[track] += count
    return offsets, totals


def recording_integrity(connection, meeting_id, chunks):
    rows = connection.execute(
        "SELECT payload_json FROM meeting_events WHERE meeting_id = ? "
        "AND type IN ('recording.sealed', 'recording.interrupted', 'recording.failed') ORDER BY seq",
        (meeting_id,),
    )
    offsets, totals = _track_offsets(chunks)
    gaps = []
    received = persisted = 0
    has_receipt = False
    for row in rows:
        event = json.loads(row["payload_json"])
        info = event.get("capture_receipt")
        if not info:
            continue
        has_receipt = True
        received += info["received_samples"]
        persisted += info["persisted_samples"]
        key = event["track"], event["epoch"]
        shift = round((offsets.get(key, 0) + info["base_samples"]) / 16)
        for gap in info["gaps"]:
            end = gap["end_ms"]
            gaps.append({
                "start_ms": shift + gap["start_ms"],
                "end_ms": None if end is None else shift + end,
                "reason": gap["reason"],
                **({"track": key[0]} if len(totals) > 1 else {}),
            })
    if not has_receipt:
        return {}
    # Dual tracks overlap in time. Report the longest confirmed track rather
    # than doubling meeting time by adding concurrent microphone and loopback.
    result = {"confirmed_duration_ms": round(max(totals.values(), default=0) / 16), "gaps": gaps}
    if received or persisted:
        result.update(received_samples=received, persisted_samples=persisted)
    return result


def recording_status(status, integrity):
    if integrity.get("gaps") and status not in ("recording", "failed"):
        return "partial_failure"
    return status
