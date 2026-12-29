"""Meeting-scoped scheduling for the Python copilot and opt-in Pi bridge."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakValueDictionary

from fastapi import HTTPException

from .. import llm_service
from ..repositories.pi_copilot_events import CopilotEvents
from .app_constants import _log
from .copilot_settings import coach_available, coach_profile, coach_requested, experimental_pi_visible as experimental_pi_visible, legacy_runtime
from .copilot_stream import publish_delta
from .copilot_v2_engine import generate_card, time_range_ms
from .copilot_v2_prompt import SHORTCUTS as SHORTCUTS
from .derivation_policy import _ensure_llm_provider_allowed_for_derivation
from .pi_copilot_tools import CopilotTools
from .runtime_policy import _coach_enabled_by_environment

TOOLS = frozenset({"lookup_project_knowledge", "get_project_briefing", "deliver_card", "stay_quiet"})
ERROR_CODES = frozenset({
    "invalid_request", "invalid_provider", "pi_invalid_request", "pi_protocol_error", "pi_provider_error",
    "pi_empty_response", "pi_transport_error", "pi_unavailable", "pi_spawn_failed", "pi_startup_timeout",
    "pi_timeout", "pi_decision_timeout", "pi_busy", "pi_cancelled", "pi_agent_error", "pi_unsupported_profile",
})
COOLDOWN_MS = 15_000
QUESTION_OR_CONCEPT = re.compile(
    r"[?？]|怎么|为什么|如何|什么是|谁来|谁负责|多少|区别|原理|能否|是不是|是否|吗[。!！]?$"
    r"|幂等|熔断|灰度|重试|一致性|事务|降级|限流|架构|算法|吞吐|回滚|[\w-]*[A-Za-z]{3,}"
)


def _provider():
    try:
        config = llm_service.LlmConfig.from_env()
        return llm_service.realtime_config(config) if config is not None else None
    except (TypeError, ValueError):
        return None


def automatic_delay_ms(segments, last_ms: int, cursor: int, now_ms: int) -> int | None:
    fresh = " ".join(s["text"] for s in segments if s["transcript_seq"] > cursor)
    length = sum(ch.isalnum() for ch in fresh)
    if not length or (length < 25 and not QUESTION_OR_CONCEPT.search(fresh)):
        return None
    return max(0, COOLDOWN_MS - max(0, now_ms - last_ms)) if last_ms else 0


def _transcript_evidence(segment):
    return {
        "source_type": "transcript", "segment_id": segment["segment_id"], "quote": segment["text"],
        "transcript_seq": segment["transcript_seq"], "revision": segment["revision"],
        "evidence_hash": segment["evidence_hash"], "start_ms": segment["started_at_ms"],
        "end_ms": segment["ended_at_ms"],
    }


def _card(job_id, intervention, segments):
    body = str(intervention.get("body") or intervention.get("speakable_line") or "").strip()
    if not body:
        raise ValueError("empty card")
    ids = set(intervention.get("evidence_segment_ids") or [])
    evidence = list(intervention.get("source_evidence") or [])
    evidence.extend(_transcript_evidence(s) for s in segments if s["segment_id"] in ids)
    return {
        "id": f"card_{job_id}", "job_id": job_id, "kind": intervention["kind"],
        "headline": str(intervention.get("headline") or "")[:32], "body": body,
        "speakable_line": intervention.get("speakable_line"),
        "grounding_mode": "grounded" if evidence else "reference", "evidence": evidence,
    }


@dataclass
class _Run:
    meeting_id: str
    job_id: str
    segments: list[dict[str, Any]]
    cursor: int
    user_request: str | None = None
    started: float = field(default_factory=time.monotonic)
    started_at_ms: int = field(default_factory=lambda: time.time_ns() // 1_000_000)

    @property
    def span(self):
        window = self.segments if self.user_request else [
            row for row in self.segments if row["transcript_seq"] > self.cursor
        ]
        return time_range_ms(window)

    @property
    def trigger_type(self):
        return "user_request" if self.user_request else "transcript_delta"

    def status(self, status, metrics=None, **extra):
        metrics = metrics or {}
        usage = metrics.get("usage") or {}
        return {
            "job_id": self.job_id, "trigger_type": self.trigger_type, "user_request": self.user_request,
            "input_transcript_seq": self.segments[-1]["transcript_seq"] if self.segments else 0,
            "status": status, "latency_ms": round((time.monotonic() - self.started) * 1_000),
            "tool_calls": int(metrics.get("tool_calls") or 0),
            "tool_names": [name for name in metrics.get("tool_names") or [] if name in TOOLS][:2],
            "tokens": int(usage.get("total_tokens") or 0), "started_at_ms": self.started_at_ms,
            "first_delta_ms": metrics.get("first_delta_ms"), "lookup_ms": metrics.get("lookup_ms"), **extra,
        }

    def legacy_request(self, config):
        recent, fresh = [], []
        for item in self.segments:
            target = fresh if item["transcript_seq"] > self.cursor else recent
            target.append({"id": item["segment_id"], "text": item["text"][-600:]})
        return {
            "request_id": self.job_id, "session_id": self.meeting_id, "_on_knowledge_lookup": lambda: None,
            "provider": {
                "base_url": config.base_url, "api_key": config.api_key, "model": config.model,
                "api_style": config.api_style, "provider_label": config.provider_label,
                "timeout_ms": 12_000, "decision_timeout_ms": 24_000,
            },
            "context": {
                "coach_profile": "copilot_v2", "priority_mode": "deep" if self.user_request else "realtime",
                "trigger_type": self.trigger_type, "user_request": self.user_request,
                "new_paragraphs": fresh[-6:], "context_paragraphs": recent[-6:],
            },
        }

    def result(self, response):
        metrics = response.get("metrics") or {}
        if (response.get("action") == "silent" or response.get("quiet_reason")) and not self.user_request:
            reason = response.get("quiet_reason") or response.get("decision_reason") or "暂无新信息"
            return self.status("quiet", metrics, quiet_reason=str(reason)[:10])
        card = response.get("card") or _card(self.job_id, response["intervention"], self.segments)
        return self.status("delivered", metrics, card={**card, "time_range_ms": self.span, "user_request": self.user_request})


class PiCopilotV2:
    def __init__(self, host):
        self.host = host
        self.events = CopilotEvents(host.v2_persistence)
        self.loop: asyncio.AbstractEventLoop | None = None
        self.tasks: set[asyncio.Task] = set()
        self.pending: dict[str, int] = {}
        self.manual_lanes: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    def selected_profile(self) -> str | None:
        # Resolving a meeting's local analysis policy must not touch a provider.
        if not _coach_enabled_by_environment() or not coach_requested(self.host):
            return None
        return coach_profile() if legacy_runtime() else "copilot_v2"

    @property
    def enabled(self):
        return (
            self.host.v2_persistence is not None
            and self.selected_profile() == "copilot_v2"
            and coach_available()
        )

    @property
    def running(self):
        return self.loop is not None and self.enabled

    async def start(self):
        self.loop = asyncio.get_running_loop()

    async def stop(self):
        self.loop = None
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.pending.clear()

    def _spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task):
        self.tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            _log.warning("meeting.copilot_v2.unavailable", error_class=type(exc).__name__)

    def snapshot(self, meeting_id, last_seq, phase):
        result = self.events.history(meeting_id, last_seq)
        enabled = phase in {"live", "interrupted"} and self.enabled
        if not enabled and not result["latest"]:
            return None
        result["enabled"] = enabled
        result["automatic"] = enabled and phase == "live" and self.automatic_enabled(meeting_id)
        return result

    def on_final(self, meeting_id):
        # The ASR producer can run on a worker thread. Only the application
        # event loop owns the cooldown and provider tasks.
        loop = self.loop
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(self._schedule, meeting_id)

    def _schedule(self, meeting_id):
        if self.loop is None:
            return
        self.pending[meeting_id] = self.pending.get(meeting_id, 0) + 1
        if self.pending[meeting_id] == 1:
            self._spawn(self._automatic(meeting_id))

    def automatic_enabled(self, meeting_id):
        store = self.host.meeting_preparation_store
        preparation = store.get(meeting_id) if store is not None else None
        if preparation:
            return preparation.proactive_suggestion_policy != "off"
        context = self.events.db.get_coach_input_context(meeting_id)
        return context["user_memory"]["preferences"].get("suggestion_policy") != "off"

    def _automatic_input(self, meeting_id):
        if not self.enabled or not self.automatic_enabled(meeting_id):
            return None
        last_ms, cursor = self.events.automatic_cursor(meeting_id)
        segments = self.events.recent_finals(meeting_id)
        delay = automatic_delay_ms(segments, last_ms, cursor, time.time_ns() // 1_000_000)
        if delay is None:
            return None
        if delay:
            return delay
        anchor = segments[-1]["transcript_seq"]
        job_id = "pi_" + uuid.uuid5(uuid.NAMESPACE_URL, f"auto:{meeting_id}:{anchor}").hex
        return _Run(meeting_id, job_id, segments, cursor)

    async def _automatic(self, meeting_id):
        try:
            while self.loop is not None:
                generation = self.pending[meeting_id]
                candidate = await asyncio.to_thread(self._automatic_input, meeting_id)
                if isinstance(candidate, int):
                    await asyncio.sleep(candidate / 1_000)
                    continue
                if candidate is not None:
                    await self._evaluate(candidate)
                if self.pending[meeting_id] == generation:
                    return
        finally:
            self.pending.pop(meeting_id, None)

    async def manual(self, meeting_id, user_request, idempotency_key):
        try:
            meeting = await asyncio.to_thread(self.events.db.get_meeting, meeting_id)
        except KeyError:
            raise HTTPException(404, detail="meeting not found") from None
        if meeting["state"] not in {"live", "interrupted"}:
            raise HTTPException(409, detail="meeting is not live")
        segments = await asyncio.to_thread(self.events.recent_finals, meeting_id)
        cursor = segments[-2]["transcript_seq"] if len(segments) > 1 else 0
        job_id = "pi_" + uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key).hex
        run = _Run(meeting_id, job_id, segments, cursor, user_request)
        if self.loop is None:
            await self._evaluate(run)
        else:
            self._spawn(self._evaluate(run))
        return {"job": {"id": job_id}, "meeting_id": meeting_id, "accepted": True, "trigger_type": "user_request"}

    def _tools(self, meeting_id):
        library = getattr(self.host.app.state, "knowledge_repository", None)
        store = self.host.meeting_preparation_store
        prep = store.get(meeting_id) if store else None
        return CopilotTools(library, meeting_id, prep.preset_id if prep else "general")

    async def _call(self, run, config):
        _ensure_llm_provider_allowed_for_derivation(config, allow_non_acceptance_execution=False)
        await asyncio.to_thread(self.host._enforce_llm_budget, run.meeting_id, purpose="realtime_coach", config=config)
        if not self.events.owns(run.meeting_id, run.job_id, run):
            return None
        if legacy_runtime():
            return await self.host.app.state.pi_coach_runtime.evaluate(run.legacy_request(config))

        span = run.span

        def on_delta(job_id, kind, headline, delta_text, accumulated_text):
            if self.events.owns(run.meeting_id, job_id, run):
                publish_delta(self.host, run.meeting_id, {
                    "job_id": job_id, "kind": kind, "headline": headline, "delta": delta_text,
                    "time_range_ms": span, "user_request": run.user_request,
                })

        tools = await asyncio.to_thread(self._tools, run.meeting_id)
        if not self.events.owns(run.meeting_id, run.job_id, run):
            return None
        return await generate_card(
            config=config, job_id=run.job_id, segments=run.segments, cursor=run.cursor,
            user_request=run.user_request, tools=tools,
            on_delta=on_delta, client=self.host._provider_client_for_lane("realtime"),
        )

    async def _evaluate(self, run):
        try:
            claimed = await asyncio.to_thread(
                self.events.claim, run.meeting_id, run.job_id, run, manual=bool(run.user_request)
            )
            if not claimed:
                return
            if run.user_request:
                # Queued questions share a lane only for the lifetime of this meeting's work.
                async with self.manual_lanes.setdefault(run.meeting_id, asyncio.Lock()):
                    await self._generate(run)
            elif await asyncio.to_thread(self.automatic_enabled, run.meeting_id):
                await self._generate(run)
        finally:
            await asyncio.to_thread(self.events.release, run.meeting_id, run.job_id, run)

    async def _generate(self, run):
        if not self.events.owns(run.meeting_id, run.job_id, run):
            return
        config = _provider() if self.enabled else None
        if config is None:
            if run.user_request:
                status = run.status("error", error="副驾已关闭或 AI 配置不可用", error_code="pi_unavailable")
                await asyncio.to_thread(self.events.publish, run.meeting_id, status, run)
            return
        metrics = {}
        try:
            response = await self._call(run, config)
            if response is None:
                return
            metrics = response.get("metrics") or {}
            status = run.result(response)
        except Exception as exc:
            metrics = getattr(exc, "metrics", None) or metrics
            code = "pi_timeout" if isinstance(exc, TimeoutError) else getattr(exc, "code", None)
            code = code if code in ERROR_CODES else "pi_runtime_error"
            status = run.status("error", metrics, error="AI 响应超时" if "timeout" in code else "AI 连接异常",
                                error_code=code)
        if self.events.owns(run.meeting_id, run.job_id, run):
            await asyncio.to_thread(self.events.publish, run.meeting_id, status, run)
        if config and metrics.get("usage"):
            await asyncio.to_thread(
                self.host._record_llm_usage, run.meeting_id, purpose="realtime_coach",
                config=config, usage=metrics["usage"],
            )
