"""Host-side model calls use host provider credentials or the configured gateway routing."""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace

import pytest

pytest.importorskip("langfuse")

import coworker_bench.agent.utils.llm as llm


@pytest.fixture
def stub_llm(monkeypatch):
    monkeypatch.setattr(llm.settings, "LITELLM_PROXY_API_BASE", "")
    monkeypatch.setattr(llm.settings, "LITELLM_PROXY_API_KEY", "")
    monkeypatch.setattr(llm, "ModelResponse", SimpleNamespace(model_validate=lambda response: response))
    captured = {}

    async def complete(**kwargs):
        captured.update(kwargs)
        captured["host_openai_key"] = os.environ.get("OPENAI_API_KEY")
        return {"ok": True}

    monkeypatch.setattr(llm, "acompletion", complete)
    return captured


def test_a_host_provider_key_is_visible_to_litellm_without_a_gateway(monkeypatch, stub_llm):
    monkeypatch.setenv("OPENAI_API_KEY", "test-provider-key")
    asyncio.run(llm.generate_response("openai/gpt-5", [], [], 30, {}))
    assert stub_llm["host_openai_key"] == "test-provider-key"
    assert "api_base" not in stub_llm


def test_gateway_routing_wins_over_model_extra_args(stub_llm):
    routing = {
        "api_base": "https://gateway.example/v1",
        "api_key": "gateway-key",
        "custom_llm_provider": "openai",
        "extra_headers": {"X-Run": "gateway"},
    }
    asyncio.run(
        llm.generate_response(
            "openai/gpt-5",
            [],
            [],
            30,
            {
                "api_base": "https://model.invalid/v1",
                "api_key": "model-key",
                "custom_llm_provider": "other",
                "extra_headers": {"X-Run": "model"},
            },
            routing=routing,
        )
    )
    assert {key: stub_llm[key] for key in routing} == routing
