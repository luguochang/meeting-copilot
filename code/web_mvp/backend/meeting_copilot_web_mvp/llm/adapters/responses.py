"""OpenAI Responses transport using the same codec as the streaming provider."""

from __future__ import annotations

from ...openai_protocol import chat_body_to_responses, responses_payload_to_chat, responses_url_for_chat_url
from .base import Json
from .chat_completions import ChatCompletionsAdapter


class ResponsesAdapter(ChatCompletionsAdapter):
    api_style = "responses"

    def encode_request(self, url: str, body: Json) -> tuple[str, Json]:
        return responses_url_for_chat_url(url), chat_body_to_responses(body, stream=False)

    def decode_response(self, payload: Json) -> Json:
        return responses_payload_to_chat(payload)
