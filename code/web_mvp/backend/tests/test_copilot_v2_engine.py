"""Wire-level Python copilot tests. These never call a remote service."""
import asyncio
import json
import time
from uuid import uuid4

import httpx
import pytest

from meeting_copilot_web_mvp.knowledge_repository import KnowledgeRepository
from meeting_copilot_web_mvp.llm_service import LlmConfig
from meeting_copilot_web_mvp.services import copilot_v2_engine as engine
from meeting_copilot_web_mvp.services.copilot_v2_prompt import CARD_LABELS, SHORTCUTS
from meeting_copilot_web_mvp.services.pi_copilot_tools import CopilotTools
from meeting_copilot_web_mvp.v2_persistence import V2Persistence

SEGMENTS = [
    dict(segment_id=f"s{i}", transcript_seq=i, revision=1, evidence_hash=f"hash{i}",
         started_at_ms=i*500, ended_at_ms=i*500+450, text=text)
    for i, text in enumerate(["大家好", "灰度发布的比例、条件和负责人是什么？"], 1)
]
BODY = "**结论**\n- 结合本场原文。\n- 背景知识：" + "灰度控制风险，熔断防止故障扩散。" * 22


def _data(item):
    value = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
    return f"data: {value}\n\n".encode()


class Wire(httpx.AsyncByteStream):
    def __init__(self, chunks, style, progress):
        self.chunks, self.style, self.progress = chunks, style, progress

    async def __aiter__(self):
        for text in self.chunks:
            if isinstance(text, float):
                await asyncio.sleep(text)
                self.progress.append("delay")
                continue
            row = ({"type": "response.output_text.delta", "delta": text} if self.style == "responses"
                   else {"choices": [{"index": 0, "delta": {"content": text}}]})
            data = _data(row)
            for pos in range(0, len(data), 7):
                yield data[pos:pos+7]
        self.progress.append("done")
        if self.style == "responses":
            yield _data({"type": "response.completed", "response": {"status": "completed",
                        "usage": {"input_tokens": 15, "output_tokens": 5, "total_tokens": 20}}})
        else:
            yield _data({"choices": [], "usage": {"prompt_tokens": 15, "completion_tokens": 5, "total_tokens": 20}})
            yield _data("[DONE]")


def turn(chunks, *, request=None, style="chat_completions", tools=None, segments=SEGMENTS, cursor=0):
    calls, deltas, sequence = [], [], []

    def serve(req):
        calls.append((req.url.path, json.loads(req.content), req.extensions["timeout"]))
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              stream=Wire(chunks, style, sequence))

    def update(*args):
        sequence.append("delta")
        deltas.append(args)

    async def run():
        base = "https://api.deepseek.com" if style != "responses" else "https://relay.example/v1"
        config = LlmConfig(base_url=base, model="test", api_key=uuid4().hex, api_style=style)
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            return await engine.generate_card(
                config=config, client=client, job_id="job", segments=segments, cursor=cursor,
                user_request=request, tools=tools or CopilotTools(None, "m", "general"), on_delta=update,
            )

    result = asyncio.run(run())
    assert len(calls) == 1
    assert result["metrics"]["usage"]["total_tokens"] == 20
    return result, deltas, calls[0], sequence


@pytest.mark.parametrize("kind", [
    "deep_answer", "concept_explain", "catch_up", "follow_up_questions",
    "suggested_reply", "knowledge_hit", "action_risk",
])
def test_streamed_kinds_evidence_and_wire(kind):
    head = f"@@CARD kind={kind} headline=标题 带空格 refs=K99, T2,T99\r\n"
    result, deltas, (path, payload, timeout), events = turn([*head, *BODY], cursor=1)
    card = result["card"]
    assert path == "/v1/chat/completions" and payload["stream"]
    assert payload["thinking"] == {"type": "disabled"} and "reasoning_effort" not in payload
    assert payload["max_tokens"] == 1200 and timeout["read"] == 25
    assert "tools" not in payload and not result["metrics"]["tool_calls"]
    assert card["headline"] == "标题 带空格" and card["kind"] == kind
    assert card["time_range_ms"] == {"start_ms": 1000, "end_ms": 1450}
    assert [item["segment_id"] for item in card["evidence"]] == ["s2"]
    assert "".join(d[3] for d in deltas) == deltas[-1][4] == card["body"] == BODY
    assert all(d[:3] == ("job", kind, card["headline"]) for d in deltas)
    assert events[0] == "delta" and 3 < len(deltas) < len(BODY) // 2


@pytest.mark.parametrize("request_text,kind", [
    ("我刚错过了什么", "catch_up"), ("我可以问什么", "follow_up_questions"),
    ("帮我组织回应", "suggested_reply"), ("解释刚说的内容", "concept_explain"),
    ("如何处理重试风暴？", "deep_answer"),
])
def test_responses_missing_header_preserves_markdown(request_text, kind):
    result, deltas, (path, payload, _), _events = turn([BODY[:2], BODY[2:]], request=request_text, style="responses")
    assert len(CARD_LABELS) == 7 and len(SHORTCUTS) == 4
    assert path == "/v1/responses" and payload["max_output_tokens"] == 1200
    assert "max_tokens" not in payload and payload["store"] is False
    assert request_text in str(payload["input"])
    card = result["card"]
    assert card["user_request"] == request_text and card["kind"] == kind
    assert card["grounding_mode"] == "reference" and not card["evidence"]
    assert card["body"] == "".join(d[3] for d in deltas) == BODY


def test_quiet_is_only_for_automatic_turns():
    result, deltas, *_ = turn(["\ufeff@@QU", "IET reason=寒暄"])
    assert not deltas and not result["card"] and result["quiet_reason"] == "寒暄"
    manual, *_ = turn(["@@QUIET reason=寒暄\n", BODY], request="帮我组织回应")
    assert manual["card"]["body"] == BODY


def test_shortcut_wins_over_wrong_kind_and_delayed_tokens_flush():
    result, deltas, _, events = turn(
        ["@@CARD kind=knowledge_hit headline=复述 refs=\n一", "二", 0.13, "三"],
        request="我可以问什么", segments=[],
    )
    assert deltas[0][1] == result["card"]["kind"] == "follow_up_questions"
    assert events[:3] == ["delta", "delta", "delay"]
    assert result["card"]["time_range_ms"] == {"start_ms": None, "end_ms": None}


def test_unknown_card_kind_keeps_all_body_without_trusting_unbound_refs():
    result, *_ = turn(["@@CARD kind=other headline=标题 refs=K1,s2\n", BODY], request="对比两种方案")
    card = result["card"]
    assert card["body"] == BODY and card["kind"] == "deep_answer" and not card["evidence"]


def test_timeout_covers_entire_stream_even_after_first_delta(monkeypatch):
    monkeypatch.setattr(engine, "TIMEOUT_SECONDS", 0.05)
    with pytest.raises(TimeoutError):
        turn(["首段", "还未发送", 0.3, "尾段"])


def test_real_scoped_fts5_and_no_lookup_after_unbind(tmp_path):
    store = V2Persistence(tmp_path / "test.db")
    library = KnowledgeRepository(tmp_path / "test.db")
    try:
        store.create_meeting(meeting_id="m", title=None, now_ms=1)
        pid = library.create_project("版本发布")["id"]
        library.bind_meeting_context("m", pid)
        doc = library.create_document(pid, "灰度发布")
        v = library.add_version(doc["id"], "灰度发布首批 5%，由小雨负责。", origin="user", expected_revision=doc["revision"])
        library.confirm_version(doc["id"], v["id"], expected_revision=library.get_document(doc["id"])["revision"])
        calls = []
        tools = CopilotTools(library, "m", "general", lambda: calls.append(time.monotonic()))
        result, _, (_, payload, _), _ = turn(["@@CARD kind=knowledge_hit headline=灰度 refs=K1,T2,K88\n首批 5%"], tools=tools)
        assert len(calls) == 1 and result["metrics"]["tool_names"] == ["lookup_project_knowledge"]
        assert "小雨" in payload["messages"][-1]["content"]
        doc_ev, speech = result["card"]["evidence"]
        assert doc_ev["document_id"] == doc["id"] and doc_ev["retrieval_mode"] == "fts5_span"
        assert speech["segment_id"] == "s2"
        briefing = CopilotTools(library, "m", "general")
        result, _, (_, payload, _), _ = turn(
            ["@@CARD kind=knowledge_hit headline=简报 refs=K1\n待确认"], tools=briefing, request="项目简报",
        )
        assert result["metrics"]["tool_names"] == ["get_project_briefing"]
        assert "不生成编号" in payload["messages"][0]["content"]
        assert not result["card"]["evidence"]
        library.bind_meeting_context("m", None)
        empty = CopilotTools(library, "m", "general", lambda: pytest.fail("unexpected lookup"))
        result, _, (_, payload, _), _ = turn(["@@CARD kind=concept_explain headline=概念 refs=K1\n解释"], tools=empty)
        assert not result["card"]["evidence"] and "小雨" not in str(payload)
    finally:
        library.close()
        store.close()
