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


def test_profile_and_client_selection_from_config(tmp_path, monkeypatch):
    from skein.__main__ import build_agent
    from skein.config import Config
    from skein.llm import (
        AnthropicCompatModel,
        OpenAICompatModel,
        build_model_client,
        profile_from_config,
    )

    default = profile_from_config(Config.from_env({}))
    assert default.protocol == "openai" and default.configured is False

    cfg = Config.from_env({
        "SKEIN_MODEL_PROTOCOL": "anthropic",
        "SKEIN_LLM_BASE": "https://gateway.example/api/anthropic/v1/messages/",
        "SKEIN_LLM_KEY": "k",
        "SKEIN_MODEL_CONTEXT_TOKENS": "1000000",
        "SKEIN_AGENT_MODEL": "m",
        "SKEIN_AGENT_REVIEWER_MODEL": "review-m",
        "SKEIN_AGENT_WORKER": "local",
        "SKEIN_AGENT_REPO": str(tmp_path / "repo"),
        "SKEIN_AGENT_COMMAND": '["true"]',
        "SKEIN_DB": str(tmp_path / "agent.db"),
    })
    profile = profile_from_config(cfg)
    assert profile.protocol == "anthropic"
    assert profile.normalized_base_url == "https://gateway.example/api/anthropic"
    assert profile.model_for("reviewer") == "review-m"
    assert profile.context_tokens == 1000000
    assert isinstance(build_model_client(profile), AnthropicCompatModel)

    openai_profile = profile_from_config(Config.from_env({
        "SKEIN_LLM_BASE": "https://gateway.example/v1/chat/completions",
        "SKEIN_LLM_KEY": "k",
    }))
    assert openai_profile.protocol == "openai"
    assert openai_profile.normalized_base_url == "https://gateway.example/v1"
    assert isinstance(build_model_client(openai_profile), OpenAICompatModel)

    with pytest.raises(ValueError):
        Config.from_env({"SKEIN_MODEL_PROTOCOL": "grpc"})

    core = build_agent(cfg)
    try:
        assert core.driver.model_env["ANTHROPIC_BASE_URL"] == "https://gateway.example/api/anthropic"
        assert core.driver.model_env["ANTHROPIC_MODEL"] == "m"
        assert core.driver.model_env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "1000000"
    finally:
        core.close()


def test_anthropic_compat_client_request_and_blocks(monkeypatch):
    from skein.llm import AnthropicCompatModel

    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={
            "content": [
                {"type": "thinking", "thinking": "internal chain"},
                {"type": "text", "text": '{"reply":"ok"}'},
            ],
            "usage": {"input_tokens": 11, "output_tokens": 7},
            "stop_reason": "end_turn",
        })

    _mock_client(monkeypatch, handler)
    model = AnthropicCompatModel(
        "https://gateway.example/api/anthropic/v1/messages/", "secret", max_tokens=500,
    )
    result = asyncio.run(model.complete("m", [
        {"role": "system", "content": "sys one"},
        {"role": "system", "content": "sys two"},
        {"role": "user", "content": "hello"},
    ]))
    assert result.content == '{"reply":"ok"}'
    assert (result.prompt_tokens, result.completion_tokens) == (11, 7)
    assert seen["path"] == "/api/anthropic/v1/messages"
    assert seen["headers"]["x-api-key"] == "secret"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["body"]["model"] == "m" and seen["body"]["max_tokens"] == 500
    assert seen["body"]["system"] == "sys one\n\nsys two"
    assert seen["body"]["messages"] == [{"role": "user", "content": "hello"}]


def test_anthropic_thinking_truncation_retries_with_larger_budget(monkeypatch):
    from skein.llm import AnthropicCompatModel

    budgets = []

    def handler(request):
        body = json.loads(request.content)
        budgets.append(body["max_tokens"])
        if len(budgets) == 1:
            return httpx.Response(200, json={
                "content": [{"type": "thinking", "thinking": "long"}],
                "stop_reason": "max_tokens",
            })
        return httpx.Response(200, json={
            "content": [{"type": "text", "text": "done"}],
            "stop_reason": "end_turn",
        })

    _mock_client(monkeypatch, handler)
    model = AnthropicCompatModel("https://gateway.example/api/anthropic", "k", max_tokens=600)
    assert asyncio.run(model.complete("m", [{"role": "user", "content": "hi"}])).content == "done"
    assert budgets == [600, 4096]


def test_worker_model_env_and_driver_precedence(tmp_path, monkeypatch):
    from skein.agent.container_driver import ContainerWorkerDriver
    from skein.agent.local_driver import LocalWorktreeWorkerDriver
    from skein.llm import ModelProfile, worker_model_env

    assert worker_model_env(ModelProfile(base_url="https://gateway.example/v1")) == {}

    openai_env = worker_model_env(ModelProfile(
        base_url="https://gateway.example/v1/chat/completions/", api_key="k", model="m",
    ))
    assert openai_env == {
        "SKEIN_MODEL_PROTOCOL": "openai",
        "SKEIN_MODEL_BASE_URL": "https://gateway.example/v1",
        "SKEIN_MODEL_API_KEY": "k",
        "SKEIN_MODEL_MODEL": "m",
        "OPENAI_BASE_URL": "https://gateway.example/v1",
        "OPENAI_API_KEY": "k",
        "OPENAI_MODEL": "m",
    }

    assert "CLAUDE_CODE_MAX_CONTEXT_TOKENS" not in openai_env
    anthropic_env = worker_model_env(ModelProfile(
        protocol="anthropic", base_url="https://gateway.example/api/anthropic/", api_key="k",
        model="m", context_tokens=1000000,
    ))
    assert anthropic_env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "1000000"
    assert anthropic_env["SKEIN_MODEL_PROTOCOL"] == "anthropic"
    assert anthropic_env["ANTHROPIC_BASE_URL"] == "https://gateway.example/api/anthropic"
    assert anthropic_env["ANTHROPIC_AUTH_TOKEN"] == "k"
    assert anthropic_env["ANTHROPIC_API_KEY"] == "k"
    assert anthropic_env["ANTHROPIC_MODEL"] == "m"

    monkeypatch.setenv("OPENAI_BASE_URL", "https://host.example/v1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    driver = LocalWorktreeWorkerDriver(
        repo_path=tmp_path,
        worktree_root=tmp_path / "wt",
        agent_command=["true"],
        pass_through=("OPENAI_BASE_URL",),
        env={"OPENAI_MODEL": "override-model"},
        model_env=openai_env,
    )
    env = driver._worker_env(tmp_path / "home")
    assert env["OPENAI_API_KEY"] == "k"
    assert env["OPENAI_BASE_URL"] == "https://host.example/v1"  # explicit pass-through wins
    assert env["OPENAI_MODEL"] == "override-model"  # configured env wins
    assert env["SKEIN_MODEL_MODEL"] == "m"

    container = ContainerWorkerDriver(
        image="img", repo_path=tmp_path, worktree_root=tmp_path / "wt",
        agent_command=["true"], model_env=anthropic_env,
    )
    container_env = container._container_env()
    assert container_env["ANTHROPIC_BASE_URL"] == "https://gateway.example/api/anthropic"
    assert container_env["ANTHROPIC_MODEL"] == "m"


def test_complete_json_retries_empty_repairs_and_validates():
    from skein.llm import ChatResult, complete_json

    class Scripted:
        def __init__(self, outputs):
            self.outputs = list(outputs)
            self.calls = []

        async def complete(self, model, messages):
            self.calls.append(messages)
            item = self.outputs.pop(0)
            if isinstance(item, Exception):
                raise item
            return ChatResult(item, 3, 4)

    client = Scripted(["", '{"reply":"ok"}'])
    reply = asyncio.run(complete_json(client, "m", [{"role": "user", "content": "hi"}]))
    assert reply.value == {"reply": "ok"}
    assert (reply.prompt_tokens, reply.completion_tokens) == (6, 8)
    assert len(client.calls) == 2

    client = Scripted(["not json", '{"ok":true}'])
    reply = asyncio.run(complete_json(client, "m", [{"role": "user", "content": "hi"}]))
    assert reply.value == {"ok": True}
    assert client.calls[1][-2] == {"role": "assistant", "content": "not json"}

    client = Scripted(['{"mode":"bad"}', '{"mode":"good"}'])
    reply = asyncio.run(complete_json(
        client, "m", [{"role": "user", "content": "hi"}],
        validate=lambda data: data["mode"] if data.get("mode") in ("good",) else (_ for _ in ()).throw(ValueError("bad mode")),
        repair=lambda issue, text: [{"role": "user", "content": f"fix {issue}"}],
    ))
    assert reply.value == "good"
    assert client.calls[1] == [{"role": "user", "content": "fix bad mode"}]

    client = Scripted(["prose", "prose"])
    with pytest.raises(ValueError):
        asyncio.run(complete_json(client, "m", [{"role": "user", "content": "hi"}]))
