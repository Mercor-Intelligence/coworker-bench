"""Every model call goes through LiteLLM: any provider works by model string plus its usual key."""

from __future__ import annotations

import pytest

from coworker_bench import provider_env, versions
from coworker_bench.grader import claude_code, gateway

KEYS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "FIREWORKS_API_KEY",
    "FIREWORKS_AI_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "DEEPSEEK_API_KEY",
    "LITELLM_PROXY_API_BASE",
    "LITELLM_PROXY_API_KEY",
)


@pytest.fixture(autouse=True)
def bare_env(monkeypatch):
    for name in KEYS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "model, key",
    [
        ("anthropic/claude-opus-5-5", "ANTHROPIC_API_KEY"),
        ("claude-sonnet-5", "ANTHROPIC_API_KEY"),
        ("openai/gpt-5.6-terra", "OPENAI_API_KEY"),
        ("deepseek/deepseek-chat", "DEEPSEEK_API_KEY"),
        (versions.JUDGE_MODEL, "FIREWORKS_API_KEY"),
    ],
)
def test_a_model_needs_only_its_own_providers_key(monkeypatch, model, key):
    assert key in (provider_env.missing_key_error(model) or "")
    monkeypatch.setenv(key, "test-key")
    assert provider_env.missing_key_error(model) is None


def test_a_missing_key_error_names_the_model_and_the_variable():
    message = provider_env.missing_key_error("openai/gpt-5.6-terra")
    assert message == "openai/gpt-5.6-terra needs OPENAI_API_KEY: set it to your key for that model's provider"
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        provider_env.require_key("openai/gpt-5.6-terra")


def test_either_fireworks_variable_will_do(monkeypatch):
    monkeypatch.setenv("FIREWORKS_AI_API_KEY", "k")
    assert provider_env.missing_key_error(versions.JUDGE_MODEL) is None


def test_a_gateway_of_your_own_holds_the_keys(monkeypatch):
    assert provider_env.missing_key_error("openai/gpt-x", provider_env.LITELLM_PROXY) is not None
    monkeypatch.setenv("LITELLM_PROXY_API_BASE", "http://proxy.example")
    assert provider_env.missing_key_error("openai/gpt-x", provider_env.LITELLM_PROXY) is not None, "the pair is needed"
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "k")
    assert provider_env.missing_key_error("openai/gpt-x", provider_env.LITELLM_PROXY) is None
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://gw.example")
    assert provider_env.missing_key_error("openai/gpt-x", provider_env.ANTHROPIC_GATEWAY) is None


def test_the_default_models_are_unchanged_and_resolve_to_their_providers():
    import litellm

    assert versions.AGENT_MODEL == "anthropic/claude-opus-5-5"
    assert versions.VCA_MODEL == versions.JUDGE_MODEL == "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash"
    providers = {
        m: litellm.get_llm_provider(m)[1] for m in (versions.AGENT_MODEL, versions.VCA_MODEL, versions.JUDGE_MODEL)
    }
    assert providers == {
        versions.AGENT_MODEL: "anthropic",
        versions.VCA_MODEL: "fireworks_ai",
        versions.JUDGE_MODEL: "fireworks_ai",
    }
    assert claude_code.judge_model() == versions.JUDGE_MODEL


@pytest.fixture
def session(monkeypatch):
    """`run_agent` with Claude Code stood in for; `seen` holds the options the session was given."""
    seen = {}
    monkeypatch.setattr(claude_code, "ensure_available", lambda: None)

    def fake_blocking(call):
        options = call.args[1]
        seen.update(options=options, env=dict(options.env))
        return claude_code.AgentResult(output={}, cost_usd=None, usage={"input_tokens": 10, "output_tokens": 5})

    monkeypatch.setattr(claude_code, "_blocking", fake_blocking)
    pytest.importorskip("claude_agent_sdk")
    return seen


def run_judge(model, tmp_path):
    return claude_code.run_agent("hi", model=model, cwd=tmp_path, allowed_tools=(), timeout=5)


def test_the_judge_needs_only_the_key_of_its_own_provider(session, monkeypatch, tmp_path):
    """A judge that is not a Claude model needs only its own provider's key: no FIREWORKS_API_KEY and no
    ANTHROPIC_BASE_URL gateway.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "openai-key")
    run_judge("openai/gpt-5.6-terra", tmp_path)
    env = session["env"]
    assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["ANTHROPIC_API_KEY"] != "openai-key", "the provider key stays in this process"
    assert session["options"].model == "openai/gpt-5.6-terra", "the gateway gets the LiteLLM model string"


def test_a_claude_judge_goes_through_the_gateway_too(session, monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "real-key")
    run_judge("anthropic/claude-opus-5-5", tmp_path)
    assert session["options"].model == "claude-opus-5-5"
    assert session["env"]["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert session["env"]["ANTHROPIC_API_KEY"] != "real-key"


def test_an_inherited_auth_token_does_not_reach_the_built_in_gateway(session, monkeypatch, tmp_path):
    """Claude Code prefers ANTHROPIC_AUTH_TOKEN over ANTHROPIC_API_KEY, so a leftover token would be sent to
    the loopback gateway instead of its own key.
    """
    monkeypatch.setenv("ANTHROPIC_API_KEY", "real-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "someone-elses-token")
    run_judge("anthropic/claude-opus-5-5", tmp_path)
    assert session["env"]["ANTHROPIC_AUTH_TOKEN"] == ""


def test_your_own_gateway_keeps_its_auth_token(session, monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://gw.example")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "gateway-token")
    run_judge(versions.JUDGE_MODEL, tmp_path)
    assert session["env"]["ANTHROPIC_AUTH_TOKEN"] == "gateway-token"


def test_the_default_judge_without_its_key_says_so(session, tmp_path):
    with pytest.raises(claude_code.AgentUnavailable, match="needs FIREWORKS_API_KEY"):
        run_judge(versions.JUDGE_MODEL, tmp_path)


def test_a_judge_on_your_own_gateway_needs_no_provider_key(session, monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://gw.example")
    run_judge(versions.JUDGE_MODEL, tmp_path)
    assert session["env"]["ANTHROPIC_BASE_URL"] == "http://gw.example"
    assert session["options"].model == versions.JUDGE_MODEL


def test_the_judges_effort_options_follow_the_model_string():
    assert claude_code.is_routed("openai/gpt-x") and claude_code.is_routed("fireworks_ai/a/b")
    assert not claude_code.is_routed("claude-opus-5-5") and not claude_code.is_routed("anthropic/claude-opus-5-5")
    assert claude_code.checked_call_args("openai/gpt-x", {"reasoning_effort": "high"}) == {"reasoning_effort": "high"}
    with pytest.raises(ValueError):
        claude_code.checked_call_args("openai/gpt-x", {"effort": "high"})


def test_a_routed_model_is_priced_by_litellm_when_the_table_has_no_price(monkeypatch):
    import litellm

    seen = {}

    def cost_per_token(**kw):
        seen.update(kw)
        return 0.5, 0.25

    monkeypatch.setattr(litellm, "cost_per_token", cost_per_token)
    usage = {"input_tokens": 10, "cache_creation_input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 7}
    assert claude_code.gateway_cost("deepseek/deepseek-chat", usage) == 0.75
    assert seen["prompt_tokens"] == 115 and seen["completion_tokens"] == 7 and seen["cache_read_input_tokens"] == 100
    monkeypatch.setattr(litellm, "cost_per_token", lambda **kw: 1 / 0)
    assert claude_code.gateway_cost("unknown/model", usage) is None
    assert claude_code.gateway_cost(versions.JUDGE_MODEL, usage) is not None


@pytest.fixture
def client(monkeypatch):
    from starlette.testclient import TestClient

    calls = []

    async def acreate(**kw):
        calls.append(kw)
        if kw.get("stream"):

            async def chunks():
                yield b'event: message_start\ndata: {"type": "message_start"}\n\n'
                yield 'event: message_stop\ndata: {"type": "message_stop"}\n\n'

            return chunks()
        return {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": kw["model"],
            "content": [{"type": "text", "text": "OK"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }

    import litellm

    monkeypatch.setattr(litellm.anthropic.messages, "acreate", acreate)
    http = TestClient(gateway.make_app("tok"))
    http.calls = calls
    return http


BODY = {"model": "openai/gpt-x", "max_tokens": 16, "messages": [{"role": "user", "content": "hi"}]}
AUTH = {"x-api-key": "tok"}


def test_the_gateway_hands_the_request_to_litellm_unchanged(client):
    reply = client.post("/v1/messages", json=BODY, headers=AUTH)
    assert reply.status_code == 200 and reply.json()["content"][0]["text"] == "OK"
    assert client.calls == [BODY]


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch):
    monkeypatch.setattr(gateway, "_WARNED_MODELS", set())


@pytest.fixture
def refusing_effort(monkeypatch):
    """The provider turns down every request that carries `output_config.effort`, and takes the rest."""
    import litellm
    from litellm.exceptions import UnsupportedParamsError

    calls = []

    async def acreate(**kw):
        calls.append(kw)
        if "effort" in (kw.get("output_config") or {}):
            raise UnsupportedParamsError(
                message="This model does not support parameters: ['reasoning_effort'].",
                model=kw["model"],
            )
        return {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": "OK"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }

    monkeypatch.setattr(litellm.anthropic.messages, "acreate", acreate)
    return calls


def test_a_refused_effort_is_dropped_and_the_call_retried_once(refusing_effort):
    """LiteLLM's map decides whether a provider takes `reasoning_effort`, and a model it cannot place
    is refused over that one parameter. The request is sent as it came, then retried without the
    effort, so the judge grades instead of reporting `judge_unavailable`."""
    from starlette.testclient import TestClient

    http = TestClient(gateway.make_app("tok"))
    body = {**BODY, "output_config": {"effort": "high", "format": {"type": "json_schema"}}}
    assert http.post("/v1/messages", json=body, headers=AUTH).status_code == 200
    assert refusing_effort[0]["output_config"] == {"effort": "high", "format": {"type": "json_schema"}}
    assert refusing_effort[1]["output_config"] == {"format": {"type": "json_schema"}}


def test_an_output_config_that_held_only_the_effort_goes_away_entirely(refusing_effort):
    from starlette.testclient import TestClient

    http = TestClient(gateway.make_app("tok"))
    http.post("/v1/messages", json={**BODY, "output_config": {"effort": "high"}}, headers=AUTH)
    assert len(refusing_effort) == 2 and "output_config" not in refusing_effort[1]


def test_an_effort_the_provider_takes_is_sent_once_and_untouched(client):
    """A model whose provider accepts the effort is never graded at a different effort."""
    body = {**BODY, "output_config": {"effort": "high"}}
    assert client.post("/v1/messages", json=body, headers=AUTH).status_code == 200
    assert client.calls == [{**BODY, "output_config": {"effort": "high"}}]


def test_another_failure_is_not_retried_and_is_reported_as_it_came(client, monkeypatch):
    import litellm

    calls = []

    class OutOfCredit(Exception):
        status_code = 402

    async def acreate(**kw):
        calls.append(kw)
        raise OutOfCredit("no credit")

    monkeypatch.setattr(litellm.anthropic.messages, "acreate", acreate)
    reply = client.post("/v1/messages", json={**BODY, "output_config": {"effort": "high"}}, headers=AUTH)
    assert reply.status_code == 402 and reply.json()["error"]["message"] == "no credit"
    assert len(calls) == 1 and calls[0]["output_config"] == {"effort": "high"}


def test_a_failure_that_names_no_effort_is_not_treated_as_one(client, monkeypatch):
    import litellm

    calls = []

    async def acreate(**kw):
        calls.append(kw)
        raise ValueError("the provider said no")

    monkeypatch.setattr(litellm.anthropic.messages, "acreate", acreate)
    reply = client.post("/v1/messages", json={**BODY, "output_config": {"effort": "high"}}, headers=AUTH)
    assert reply.status_code == 500 and "the provider said no" in reply.json()["error"]["message"]
    assert len(calls) == 1


def test_a_provider_that_names_the_parameter_in_its_own_words_also_gets_the_retry(client, monkeypatch):
    import litellm

    calls = []

    async def acreate(**kw):
        calls.append(kw)
        if "effort" in (kw.get("output_config") or {}):
            raise ValueError('Invalid JSON payload received. Unknown name "reasoning_effort": Cannot find field.')
        return {"content": [{"type": "text", "text": "OK"}]}

    monkeypatch.setattr(litellm.anthropic.messages, "acreate", acreate)
    reply = client.post("/v1/messages", json={**BODY, "output_config": {"effort": "low"}}, headers=AUTH)
    assert reply.status_code == 200 and len(calls) == 2 and "output_config" not in calls[1]


def test_a_claude_judge_sends_its_effort_as_it_came(client):
    """Anthropic takes `output_config.effort` itself, so no map lookup stands between it and the request."""
    body = {**BODY, "model": "claude-opus-5-5", "output_config": {"effort": "high"}}
    client.post("/v1/messages", json=body, headers=AUTH)
    assert client.calls == [body]


def test_the_warning_is_said_once_per_model_even_from_many_threads(monkeypatch, capsys):
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(gateway._warn_once, ["openai/gpt-x"] * 16))
    gateway._warn_once("openai/gpt-x")
    said = capsys.readouterr().err
    assert said.count("openai/gpt-x") == 1


def test_the_gateway_streams_the_replies_events(client):
    reply = client.post("/v1/messages", json={**BODY, "stream": True}, headers=AUTH)
    assert reply.headers["content-type"].startswith("text/event-stream")
    assert reply.text.count("event: ") == 2


def test_the_gateway_refuses_a_request_without_its_key(client):
    assert client.post("/v1/messages", json=BODY).status_code == 401
    assert client.post("/v1/messages", json=BODY, headers={"x-api-key": "other"}).status_code == 401
    assert client.calls == []


def test_a_provider_error_keeps_its_status_so_claude_code_retries_it(client, monkeypatch):
    import litellm

    class RateLimited(Exception):
        status_code = 429

    async def acreate(**kw):
        raise RateLimited("slow down")

    monkeypatch.setattr(litellm.anthropic.messages, "acreate", acreate)
    reply = client.post("/v1/messages", json=BODY, headers=AUTH)
    assert reply.status_code == 429
    assert reply.json() == {"type": "error", "error": {"type": "api_error", "message": "slow down"}}


def test_the_beta_header_goes_only_to_an_anthropic_model(client):
    beta = {**AUTH, "anthropic-beta": "context-1m"}
    client.post("/v1/messages", json={**BODY, "model": "claude-opus-5-5"}, headers=beta)
    client.post("/v1/messages", json=BODY, headers=beta)
    assert client.calls[0]["extra_headers"] == {"anthropic-beta": "context-1m"}
    assert "extra_headers" not in client.calls[1]


def test_serve_runs_a_loopback_server_only_for_the_block(monkeypatch):
    import litellm
    import requests

    async def acreate(**kw):
        return {"content": [{"type": "text", "text": "pong"}]}

    monkeypatch.setattr(litellm.anthropic.messages, "acreate", acreate)
    with gateway.serve() as (url, key):
        assert url.startswith("http://127.0.0.1:")
        reply = requests.post(
            url + "/v1/messages",
            json=BODY,
            headers={"x-api-key": key},
            timeout=10,
            proxies={"http": None, "https": None},
        )
        assert reply.json()["content"][0]["text"] == "pong"
    with pytest.raises(requests.ConnectionError):
        requests.post(
            url + "/v1/messages",
            json=BODY,
            headers={"x-api-key": key},
            timeout=3,
            proxies={"http": None, "https": None},
        )


def test_provider_env_leaves_the_process_environment_alone_even_when_run_concurrently(monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("OPENAI_API_KEY", "keep-me")
    before = dict(os.environ)
    seen = []

    def call(model):
        names = provider_env.provider_env(model)
        seen.append(os.environ.get("OPENAI_API_KEY"))
        return names

    with ThreadPoolExecutor(8) as pool:
        results = list(
            pool.map(call, ["openai/gpt-x", "bedrock/anthropic.x", "claude-opus-5-5", "vendor/unplaceable"] * 8)
        )
    assert dict(os.environ) == before and set(seen) == {"keep-me"}
    assert results[0] == ["OPENAI_API_KEY", "OPENAI_BASE_URL"] and results[3] == []
    assert "AWS_ACCESS_KEY_ID" in results[1]


def test_a_provider_that_is_not_listed_is_a_clear_error():
    with pytest.raises(ValueError, match=r"'cohere' provider.*PROVIDER_ENV"):
        provider_env.provider_env("cohere/command-r")
