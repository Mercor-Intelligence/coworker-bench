"""`LLM_MAX_RETRIES` bounds the retry ladder a compiled coworker gets: the compiler writes the turn's attempt
count into its env (compiler/coordinator.py), and utils/llm.py reads it at import.
"""

from __future__ import annotations

import asyncio
import importlib

import pytest

pytest.importorskip("langfuse")

from litellm.exceptions import RateLimitError

import coworker_bench.agent.utils.llm as llm


@pytest.fixture
def reloaded(monkeypatch):
    """utils/llm.py loaded under the given LLM_MAX_RETRIES; restored to the env's own afterwards."""

    def load(value):
        monkeypatch.setenv("LLM_MAX_RETRIES", value)
        return importlib.reload(llm)

    yield load
    importlib.reload(llm)


def test_a_compiled_attempt_count_caps_the_ladder(reloaded, monkeypatch):
    module = reloaded("3")
    calls = 0

    async def fail(**kwargs):
        nonlocal calls
        calls += 1
        raise RateLimitError("429", llm_provider="openai", model="m")

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(module, "acompletion", fail)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    with pytest.raises(RateLimitError):
        asyncio.run(module.generate_response("openai/gpt-x", [], [], llm_response_timeout=1, extra_args={}))
    assert calls == 3


def test_an_unset_attempt_count_keeps_the_default(reloaded, monkeypatch):
    module = reloaded("3")
    monkeypatch.delenv("LLM_MAX_RETRIES")
    importlib.reload(module)
    assert module._MAX_RETRIES == 10
