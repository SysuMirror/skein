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


def _mock_client(monkeypatch, handler):
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler)),
    )


def test_base_accepts_a_full_endpoint_or_trailing_slash(monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    _mock_client(monkeypatch, handler)
    for base in (
        "https://gateway.example/v4/",
        "https://gateway.example/v4/chat/completions",
    ):
        model = OpenAICompatModel(base, "k")
        assert asyncio.run(model.complete("m", [{"role": "user", "content": "hi"}])).content == "ok"
    assert seen == [
        "https://gateway.example/v4/chat/completions",
        "https://gateway.example/v4/chat/completions",
    ]


def test_reasoning_truncation_retries_once_with_a_larger_budget(monkeypatch):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body["max_tokens"])
        if len(seen) == 1:
            return httpx.Response(200, json={"choices": [{
                "finish_reason": "length",
                "message": {"content": "", "reasoning_content": "long chain of thought"},
            }]})
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop",
            "message": {"content": '{"reply":"ok"}', "reasoning_content": "done"},
        }]})

    _mock_client(monkeypatch, handler)
    model = OpenAICompatModel("https://gateway.example/v4", "k", max_tokens=1200)
    result = asyncio.run(model.complete("m", [{"role": "user", "content": "hi"}]))
    assert result.content == '{"reply":"ok"}'
    assert len(seen) == 2 and seen[1] > seen[0]
    assert seen[1] == 4800


def test_visible_content_is_not_retried_even_with_thinking(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop",
            "message": {"content": "done", "reasoning_content": "thought"},
        }]})

    _mock_client(monkeypatch, handler)
    model = OpenAICompatModel("https://gateway.example/v4", "k")
    assert asyncio.run(model.complete("m", [{"role": "user", "content": "hi"}])).content == "done"
    assert len(calls) == 1


def test_gateway_error_keeps_status_and_response_detail(monkeypatch):
    _mock_client(
        monkeypatch,
        lambda request: httpx.Response(400, json={"error": {"message": "unknown model"}}),
    )
    model = OpenAICompatModel("https://gateway.example/v4", "k")
    with pytest.raises(Exception) as excinfo:
        asyncio.run(model.complete("missing-model", [{"role": "user", "content": "hi"}]))
    message = str(excinfo.value)
    assert "HTTP 400" in message and "unknown model" in message
