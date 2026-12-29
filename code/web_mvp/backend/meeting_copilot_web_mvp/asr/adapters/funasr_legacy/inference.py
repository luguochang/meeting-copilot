from __future__ import annotations

import base64
import json
import queue
import time
import uuid

from meeting_copilot_web_mvp import asr_resource_guard as resource_guard

from .offline_config import RefinementResult


def _send_refinement(self, pcm16, deadline, generation):
    process = self._process
    assert process is not None and process.stdin is not None
    request_id = uuid.uuid4().hex
    request = {
        "command": "refine",
        "request_id": request_id,
        "sample_rate": 16_000,
        "pcm16_base64": base64.b64encode(pcm16).decode("ascii"),
    }
    serialized_request = json.dumps(request, ensure_ascii=False) + "\n"
    if deadline - time.monotonic() <= 0:
        return RefinementResult(text="", status="failed", reason="offline_request_deadline_expired")
    try:
        process.stdin.write(serialized_request)
        process.stdin.flush()
    except (OSError, ValueError):
        self._failure_locked(generation, code="worker_write_failed", exit_code=process.poll(), reason="worker_write_failed")
        self._stop_locked(reason="worker_write_failed")
        return RefinementResult(text="", status="failed", reason=self._resource_reason_locked("offline_worker_write_failed"))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            self._failure_locked(generation, code="worker_timeout", exit_code=process.poll(), reason="worker_timeout")
            self._stop_locked(reason="worker_timeout")
            return RefinementResult(text="", status="failed", reason=self._resource_reason_locked("offline_worker_timeout"))
        try:
            response = self._responses.get(timeout=remaining)
        except queue.Empty:
            self._failure_locked(generation, code="worker_timeout", exit_code=process.poll(), reason="worker_timeout")
            self._stop_locked(reason="worker_timeout")
            return RefinementResult(text="", status="failed", reason=self._resource_reason_locked("offline_worker_timeout"))
        if response.get("event_type") == "worker_exit":
            self._failure_locked(generation, code=str(response.get("error_code") or "worker_exited"),
                                 exit_code=generation.process.poll())
            self._stop_locked(reason="worker_exit")
            return RefinementResult(text="", status="failed", reason=self._resource_reason_locked("offline_worker_exited"))
        if response.get("request_id") != request_id:
            continue
        if generation.failure_code in resource_guard.RESOURCE_ERROR_CODES:
            self._failure_locked(generation, code=generation.failure_code, exit_code=process.poll())
            self._stop_locked(reason=generation.failure_code)
            return RefinementResult(text="", status="failed", reason=generation.failure_code)
        self.completed_request_count += 1
        if response.get("status") != "ok":
            return RefinementResult(text="", status="failed", reason="offline_worker_failed")
        text = str(response.get("text") or "").strip()
        model_id = str(response.get("model_id") or self.components[2].name)
        if not text:
            return RefinementResult(text="", status="empty", model_id=model_id, reason="offline_text_empty")
        return RefinementResult(text=text, status="refined", model_id=model_id)
