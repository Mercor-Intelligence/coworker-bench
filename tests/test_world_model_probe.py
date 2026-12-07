"""The boot probe checks the coworker route without exposing provider errors."""

import asyncio
import sys
from types import SimpleNamespace

import httpx
import litellm
import pytest

from coworker_bench.harbor.container import world_model_probe


def _mock_response(monkeypatch, response):
    monkeypatch.setitem(
        sys.modules,
        "coworker_bench.agent.utils.llm",
        SimpleNamespace(generate_response=SimpleNamespace(__wrapped__=response)),
    )


@pytest.mark.parametrize("error,status", [(litellm.AuthenticationError, 401), (litellm.PermissionDeniedError, 403)])
def test_a_rejected_key_exits_without_retrying_or_printing_the_provider_error(monkeypatch, capsys, error, status):
    calls = 0

    async def rejected(**kwargs):
        nonlocal calls
        calls += 1
        response = httpx.Response(status, request=httpx.Request("POST", "https://example.test"))
        raise error(message="provider included the secret", llm_provider="fireworks_ai", model="", response=response)

    monkeypatch.delenv("CB_WORLD_GOLD", raising=False)
    monkeypatch.setenv("CB_VCA_MODEL", "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash")
    _mock_response(monkeypatch, rejected)
    assert world_model_probe.main() == 1
    assert calls == 1
    output = capsys.readouterr().out
    assert "fireworks_ai: authentication failed" in output
    assert "FIREWORKS_API_KEY" in output
    assert "secret" not in output


def test_the_coworker_probe_has_a_deadline(monkeypatch):
    calls = 0

    async def waiting(**kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(60)

    monkeypatch.delenv("CB_WORLD_GOLD", raising=False)
    monkeypatch.setenv("CB_VCA_MODEL", "openrouter/example")
    monkeypatch.setattr(world_model_probe, "PROBE_TIMEOUT_SEC", 0.001)
    monkeypatch.setattr(world_model_probe, "RETRY_BACKOFF_SEC", 0)
    _mock_response(monkeypatch, waiting)
    assert "openrouter: timed out" in asyncio.run(world_model_probe.probe())
    assert calls == 2


@pytest.mark.parametrize("error", [litellm.APIConnectionError, litellm.RateLimitError, litellm.InternalServerError])
def test_the_coworker_probe_can_recover_after_a_failed_request(monkeypatch, error):
    events = []

    async def wait(seconds):
        events.append(seconds)

    async def respond(**kwargs):
        events.append("request")
        if events == ["request"]:
            raise error(message="temporary failure", llm_provider="openrouter", model="")

    monkeypatch.delenv("CB_WORLD_GOLD", raising=False)
    monkeypatch.setenv("CB_VCA_MODEL", "openrouter/example")
    monkeypatch.setattr(world_model_probe.asyncio, "sleep", wait)
    _mock_response(monkeypatch, respond)
    assert asyncio.run(world_model_probe.probe()) is None
    assert events == ["request", world_model_probe.RETRY_BACKOFF_SEC, "request"]


def test_the_scripted_world_does_not_probe(monkeypatch):
    monkeypatch.setenv("CB_WORLD_GOLD", "1")
    monkeypatch.setenv("CB_VCA_MODEL", "invalid")
    assert world_model_probe.main() == 0
