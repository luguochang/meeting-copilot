"""Exercise adapter dispatch on both JSON clients with no network or credentials."""
import asyncio

import httpx
import pytest

from meeting_copilot_web_mvp import llm_service
from meeting_copilot_web_mvp.llm.adapters import (
    ChatCompletionsAdapter,
    LlmAdapterProtocol,
    ResponsesAdapter,
    get_llm_adapter,
    register_llm_adapter,
    unregister_llm_adapter,
)


@pytest.mark.parametrize("host,label,expected", [
    ("https://api.deepseek.com/v1", "gateway", True),
    ("https://proxy.example", "deepseek", True),
    ("http://127.0.0.1:11434", "ollama", False),
    ("https://deepseek.com.example", "gateway", False),
])
def test_chat_completions_options(host, label, expected):
    config = llm_service.LlmConfig(host, "", "model", provider_label=label)
    adapter = get_llm_adapter(config.api_style)
    assert isinstance(adapter, LlmAdapterProtocol)
    assert adapter.token_limit(config, 19) == {("max_tokens" if expected else "max_completion_tokens"): 19}
    assert adapter.reasoning_options(config) == ({"thinking": {"type": "disabled"}} if expected else {})
    url = f"{config.base_url}/v1/chat/completions"
    assert adapter.encode_request(url, {"model": config.model}) == (url, {"model": "model"})


def test_responses_protocol_normalizes_request_and_output():
    adapter = get_llm_adapter(" Responses ")
    assert isinstance(adapter, ResponsesAdapter)
    url, body = adapter.encode_request("https://gateway.example/prefix/v1/chat/completions", {
        "model": "m", "messages": [{"role": "user", "content": "ok"}], "max_completion_tokens": 15,
    })
    assert url == "https://gateway.example/prefix/v1/responses"
    assert body["max_output_tokens"] == 15
    assert not body["stream"] and not body["store"]
    reply = adapter.decode_response({"output_text": "ok"})
    assert reply["choices"][0]["message"]["content"] == "ok"


class CustomAdapter(ChatCompletionsAdapter):
    api_style = "custom"

    def encode_request(self, url, body):
        return url.replace("/v1/chat/completions", "/ask"), {"query": body["messages"][0]["content"]}

    def decode_response(self, payload):
        return {"choices": [{"message": {"content": payload["reply"]}}]}


def test_registered_adapter_used_by_sync_and_async_clients(monkeypatch):
    async def check_async():
        def serve(request):
            assert request.url.path == "/ask"
            assert request.content == b'{"query":"test"}'
            return httpx.Response(200, json={"reply": "answer"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as transport:
            client = llm_service.AsyncHttpxLlmClient(api_style="custom", client=transport)
            data = await client.post_json("https://gateway.example/v1/chat/completions", {},
                                          {"messages": [{"content": "test"}]}, 1)
            assert data["choices"][0]["message"]["content"] == "answer"

    def post(_client, url, _headers, body):
        assert url == "https://gateway.example/ask"
        assert body == {"query": "请回复 OK。"}
        return httpx.Response(200, json={"reply": "ok"})

    register_llm_adapter(CustomAdapter())
    try:
        with pytest.raises(ValueError):
            register_llm_adapter(CustomAdapter())
        config = llm_service.LlmConfig("https://gateway.example", "", "m", api_style="custom")
        monkeypatch.setattr(llm_service, "_provider_post", post)
        assert llm_service.probe_text_gateway(config)["operational"]
        asyncio.run(check_async())
    finally:
        unregister_llm_adapter("custom")
    with pytest.raises(ValueError):
        llm_service.LlmConfig("https://gateway.example", "", "m", api_style="custom")


def test_builtin_adapters_cannot_be_replaced_or_removed():
    with pytest.raises(ValueError):
        register_llm_adapter(ChatCompletionsAdapter())
    with pytest.raises(ValueError):
        unregister_llm_adapter("responses")
