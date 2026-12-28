"""Count the transport, durable journal and terminal sample clocks independently."""
from __future__ import annotations

import json
from typing import Any


def _ms(samples: int) -> int:
    return round(samples * 1000 / 16000)


class CaptureReceipt:
    def __init__(self, commit):
        self.commit = commit
        self.received = 0
        self.client_samples = None
        self.persisted = 0
        self.previous = 0
        self.last_progress = 0
        self.native_start = None
        self.native_end = None
        self.gaps = []
        self.ended = False
        self._restoring = True

    def begin(self) -> None:
        self._restoring = False

    def chunk_committed(self, chunk: dict) -> None:
        if self.commit:
            self.commit(chunk)
        count = int(chunk["sample_count"])
        if self._restoring:
            self.previous += count
        else:
            self.persisted += count

    def accept(self, pcm: bytes, frame) -> None:
        count = len(pcm) // 4
        if frame is not None:
            if self.native_start is None:
                self.native_start = frame.timestamp_ms
            start = frame.timestamp_ms - self.native_start
            if self.native_end is not None and start > self.native_end + 1:
                self._gap(self.native_end, start, "source_timestamp_gap")
            self.native_end = start + _ms(count)
        self.received += count

    def decode_end(self, message: dict) -> dict:
        text = message.get("text")
        if text == "END":
            self.ended = True
        elif isinstance(text, str) and text.lstrip().startswith("{"):
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                return message
            if isinstance(data, dict) and data.get("command") == "END":
                samples = data.get("sent_samples")
                if type(samples) is int and 0 <= samples < 2**53:
                    self.client_samples = samples
                else:
                    self._gap(_ms(self.received), None, "invalid_sample_count")
                self._client_gaps(data.get("client_gaps", []))
                self.ended = True
                return {**message, "text": "END"}
        return message

    def _client_gaps(self, gaps) -> None:
        # Frames discarded by browser backpressure never enter sent_samples.
        # Trust only bounded numeric ranges and never persist client-supplied text.
        if not isinstance(gaps, list):
            self._gap(0, None, "invalid_client_gaps")
            return
        for gap in gaps[:128]:
            if not isinstance(gap, dict):
                self._gap(0, None, "invalid_client_gaps")
                return
            start, end = gap.get("start_ms"), gap.get("end_ms")
            if type(start) is not int or not 0 <= start < 2**53:
                self._gap(0, None, "invalid_client_gaps")
                return
            if end is not None and (type(end) is not int or not start <= end < 2**53):
                self._gap(start, None, "invalid_client_gaps")
                return
            self._gap(start, end, "browser_queue_overflow")
        if len(gaps) > 128:
            self._gap(0, None, "additional_gaps")

    def _gap(self, start: int, end: int | None, reason: str) -> None:
        if len(self.gaps) < 128:
            self.gaps.append(dict(start_ms=start, end_ms=end, reason=reason))
        elif self.gaps[-1]["reason"] != "additional_gaps":
            self.gaps[-1] = dict(start_ms=self.gaps[-1]["start_ms"], end_ms=None, reason="additional_gaps")

    def _verify(self, asset: dict, interrupted: bool) -> None:
        end = _ms(self.received)
        if self.client_samples is not None and self.client_samples != self.received:
            claimed = _ms(self.client_samples)
            reason = "missing_tail" if claimed >= end else "client_count_mismatch"
            self._gap(min(end, claimed), max(end, claimed), reason)
        if interrupted or not self.ended:
            self._gap(end, None, "transport_interrupted")
        if self.native_end is not None and abs(self.native_end - end) > 1 and not self.gaps:
            self._gap(min(end, self.native_end), max(end, self.native_end), "source_end_mismatch")
        total = self.previous + self.persisted
        reported = int(asset.get("sample_count") or 0)
        if not asset.get("saved") or reported != total or int(asset.get("duration_ms") or 0) != _ms(total):
            self.persisted = max(0, min(self.persisted, reported - self.previous))
            self._gap(_ms(self.persisted), end, "journal_mismatch")
        if self.persisted != self.received:
            self._gap(min(_ms(self.persisted), end), max(_ms(self.persisted), end), "sample_count_mismatch")

    def fields(self, status: str) -> dict[str, Any]:
        return {
            "audio_status": status, "recording_saved": status == "saved",
            "confirmed_duration_ms": _ms(self.persisted), "persisted_samples": self.persisted,
            "received_samples": self.received, "received_end_ms": _ms(self.received),
            "sent_samples": self.client_samples, "gaps": self.gaps,
        }

    def seal(self, asset: dict, interrupted: bool) -> dict:
        self._verify(asset, interrupted)
        status = "partial" if self.gaps else "saved" if self.persisted else "unknown"
        fields = self.fields(status)
        # saved indicates the presence of a playable asset in the legacy API.
        # status and recording_saved describe completeness of this connection.
        return {**asset, **fields, "status": status, "capture_receipt": {**fields, "base_samples": self.previous}}

    def seal_failure(self) -> dict:
        end = _ms(self.received) if self.received > self.persisted else None
        self._gap(_ms(self.persisted), end, "recording_seal_failed")
        fields = self.fields("partial")
        return {
            **fields, "saved": False, "status": "partial", "capture_receipt": fields,
            "error_code": "recording_seal_failed",
        }

    async def progress(self, websocket):
        if self.persisted <= self.last_progress:
            return
        self.last_progress = self.persisted
        await websocket.send_text(json.dumps({
            "event_type": "recording_progress", "supports_end_samples": True,
            **self.fields("recording"),
        }))


def end_receipt(asset: dict | None) -> dict:
    data = dict((asset or {}).get("capture_receipt") or {})
    data.pop("base_samples", None)
    return data
