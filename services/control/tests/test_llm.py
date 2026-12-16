"""The Router's model client: JSON extraction and the request it sends."""

import asyncio
import json

import httpx
import pytest

from skein.llm import OpenAICompatModel, parse_json_object


@pytest.mark.parametrize(
    "text",
    [
        '{"reply": "ok", "actions": []}',
        '```json\n{"reply": "ok"}\n```',
        'Sure:\n{"reply": "ok", "actions": [{"tool": "inspect"}]} trailing',
        '<tool_call>\n<function={"reply": "ok", "actions": [{"tool": "dispatch"}]}>',
        'noise {"tool": "x"} then {"reply": "ok", "actions": []}',
    ],
)
def test_parse_json_object_returns_the_router_reply(text):
    assert parse_json_object(text)["reply"] == "ok"


def test_parse_json_object_rejects_text_without_an_object():
    assert parse_json_object("") is None
    assert parse_json_object("no json here") is None


def test_the_request_carries_the_budget_and_extra_fields(monkeypatch):
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"reply":"ok"}'}}]}
        )

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler)),
    )
    model = OpenAICompatModel(
        "https://gateway.example/v1",
        "k",
        max_tokens=3000,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )

    result = asyncio.run(model.complete("m", [{"role": "user", "content": "hi"}]))

    assert result.content == '{"reply":"ok"}'
    assert seen["max_tokens"] == 3000
    assert seen["chat_template_kwargs"] == {"enable_thinking": False}
