"""One bounded local retrieval and one streaming provider turn, without a sidecar."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import asdict

import httpx

from .. import llm_service
from ..streaming_llm_provider import OpenAICompatibleStreamingProvider, ProviderErrorCategory, StreamingProviderError
from .copilot_tools_registry import CopilotToolContext, default_registry
from .copilot_v2_prompt import CARD_LABELS, SHORTCUTS, messages
from .pi_copilot_tools import CopilotTools

TIMEOUT_SECONDS = 25
TOKEN_LIMIT = 1200


def time_range_ms(segments):
    def limit(field, operation):
        return operation((s[field] for s in segments if isinstance(s.get(field), int)), default=None)

    return {"start_ms": limit("started_at_ms", min), "end_ms": limit("ended_at_ms", max)}


def _evidence(segment):
    return {
        "source_type": "transcript", "segment_id": segment["segment_id"], "quote": segment["text"],
        "transcript_seq": segment["transcript_seq"], "revision": segment["revision"],
        "evidence_hash": segment["evidence_hash"], "start_ms": segment.get("started_at_ms"),
        "end_ms": segment.get("ended_at_ms"),
    }


def _bind(tools, segments, refs):
    by_ref = {f"T{i}": s for i, s in enumerate(segments, 1)}
    response = {"intervention": {"evidence_refs": refs}}
    tools.bind(response, {"new_paragraphs": [{"id": key} for key in by_ref]})
    bound = response["intervention"]
    return bound["source_evidence"] + [_evidence(by_ref[key]) for key in bound["evidence_segment_ids"]]


class _CardStream:
    """Only buffer a possible protocol line. Never wait for a newline in ordinary prose."""

    def __init__(self, job_id, user_request, on_delta):
        self.job_id = job_id
        self.request = user_request
        self.on_delta = on_delta
        self.kind = SHORTCUTS.get(user_request, "deep_answer")
        self.headline = CARD_LABELS[self.kind]
        self.refs = []
        self.quiet = None
        self.header = ""
        self.body = ""
        self.sent = 0
        self.first = None
        self.timer = None

    def _metadata(self, line):
        if line.startswith("@@QUIET") and not self.request:
            self.quiet = (line.partition("reason=")[2].strip() or "暂无新信息")[:10]
        if not line.startswith("@@CARD"):
            return
        kind = re.search(r"\bkind\s*=\s*([a-z_]+)", line)
        if self.request not in SHORTCUTS and kind and kind[1] in CARD_LABELS:
            self.kind = kind[1]
        title = re.search(r"\bheadline\s*=\s*(.*?)(?=\s+refs\s*=|$)", line)
        self.headline = (title[1].strip()[:16] if title else "") or CARD_LABELS[self.kind]
        refs = re.search(r"\brefs\s*=\s*(.*)", line)
        if refs:
            self.refs = re.findall(r"(?<!\w)[KT][1-9]\d*(?!\w)", refs[1])

    def _read_header(self, chunk, final=False):
        self.header += chunk
        clean = self.header.lstrip("\ufeff \t\r\n")
        markers = ("@@CARD", "@@QUIET")
        possible = any(m.startswith(clean) or clean.startswith(m) for m in markers)
        if not final and possible and "\n" not in clean and len(self.header) < 512:
            return ""
        original, self.header = self.header, None
        if not clean.startswith(markers):
            return original
        line, sep, rest = clean.partition("\n")
        if not sep and not line.startswith("@@QUIET"):
            return original
        self._metadata(line.strip())
        return rest

    def feed(self, delta):
        text = delta.text if self.header is None else self._read_header(delta.text)
        if text and not self.quiet:
            self._append(text)

    def _append(self, text):
        self.body += text
        if self.first is None or len(self.body) - self.sent >= 16:
            self.flush()
        elif self.timer is None:
            self.timer = asyncio.get_running_loop().call_later(0.060, self.flush)

    def cancel_timer(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def flush(self):
        self.cancel_timer()
        delta = self.body[self.sent:]
        if not delta or (not self.sent and not delta.strip()):
            return
        if self.first is None:
            self.first = time.monotonic()
        self.sent = len(self.body)
        self.on_delta(self.job_id, self.kind, self.headline, delta, self.body)

    def finish(self):
        if self.header is not None:
            remainder = self._read_header("", final=True)
            if remainder and not self.quiet:
                self._append(remainder)
        self.flush()
        if not self.quiet and not self.body.strip():
            raise ValueError("empty copilot response")

    def card(self, evidence, span):
        return {
            "id": f"card_{self.job_id}", "job_id": self.job_id, "kind": self.kind,
            "headline": self.headline, "body": self.body, "speakable_line": None,
            "grounding_mode": "grounded" if evidence else "reference", "evidence": evidence,
            "time_range_ms": span, "user_request": self.request,
        }


async def _complete(config, client, prompt, stream):
    options = llm_service._completion_token_parameter(config, TOKEN_LIMIT)
    if config.api_style == "chat_completions":
        options.update(llm_service._reasoning_compatibility_parameters(config))
    async with OpenAICompatibleStreamingProvider(
        base_url=config.base_url, api_key=config.api_key, model=config.model, api_style=config.api_style,
        client=client, timeout_seconds=TIMEOUT_SECONDS, allow_non_streaming_fallback=False,
    ) as provider:
        try:
            result = await provider.complete(prompt, on_delta=stream.feed, **options)
            stream.finish()
            return asdict(result.usage) if result.usage else {}
        except StreamingProviderError as exc:
            if exc.category == ProviderErrorCategory.TIMEOUT:
                raise TimeoutError("copilot deadline exceeded") from None
            raise
        finally:
            stream.cancel_timer()


async def generate_card(
    *, config: llm_service.LlmConfig, job_id: str, segments: list[dict], user_request: str | None,
    tools: CopilotTools, on_delta, cursor: int = 0, client: httpx.AsyncClient | None = None,
):
    """Broadcast transient text and return a single decision for the caller to commit."""
    start = time.monotonic()
    stream = _CardStream(job_id, user_request, on_delta)
    fresh = [s for s in segments if s["transcript_seq"] > cursor]
    window = segments if user_request else fresh
    async with asyncio.timeout(TIMEOUT_SECONDS):
        ctx = CopilotToolContext.build(tools, window, user_request)
        result = await default_registry.run(ctx)
        names = result.names
        lookup_ms = round((time.monotonic() - start) * 1000, 2) if names else 0
        prompt = messages(segments, cursor, user_request, tools.has_scope, result.knowledge, result.supplement)
        usage = await _complete(config, client, prompt, stream)
        card = None
        if not stream.quiet:
            evidence = await asyncio.to_thread(_bind, tools, segments, stream.refs)
            card = stream.card(evidence, time_range_ms(window))
    metrics = {
        "tool_names": names, "tool_calls": len(names), "lookup_ms": lookup_ms, "usage": usage,
        "first_delta_ms": round((stream.first - start) * 1000) if stream.first is not None else None,
    }
    return {"card": card, "quiet_reason": stream.quiet, "metrics": metrics}
