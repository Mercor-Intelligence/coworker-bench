"""The loop keeps its last model call's outcome in a file, for a run Harbor stops for time."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

pytest.importorskip("langfuse")

from litellm.exceptions import RateLimitError, Timeout

from coworker_bench.agent import main as agent_main
from coworker_bench.agent.utils import decorators
from coworker_bench.agent.utils.decorators import with_retry

HARNESS = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "harbor" / "agent.py"


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def state(tmp_path, monkeypatch):
    path = tmp_path / "provider_state.json"
    monkeypatch.setattr(decorators, "llm_try_observer", agent_main.provider_state_writer(str(path)))
    return path


def _rate_limit() -> RateLimitError:
    return RateLimitError("429 too many requests", llm_provider="openai", model="m")


def _connect_timeout() -> Timeout:
    try:
        raise httpx.ConnectTimeout("connect")
    except httpx.TimeoutException:
        try:
            raise Timeout("Connection timed out", model="m", llm_provider="openai")
        except Timeout as e:
            return e


def _call(*outcomes):
    pending = list(outcomes)

    @with_retry(max_retries=len(outcomes), base_backoff=0, jitter=0)
    async def call():
        outcome = pending.pop(0)
        if outcome is not None:
            raise outcome
        return "answer"

    async def run():
        try:
            return await call()
        except Exception as e:  # noqa: BLE001
            return e

    return asyncio.run(run())


def test_a_provider_failure_is_written_as_an_outage(state):
    assert isinstance(_call(_rate_limit()), RateLimitError)
    assert _read(state)["outage"] is True and "RateLimitError" in _read(state)["error"]


def test_a_connect_timeout_is_an_outage(state):
    _call(_connect_timeout())
    assert _read(state)["outage"] is True


def test_one_slow_response_is_not_an_outage(state):
    _call(Timeout("Request timed out", model="m", llm_provider="openai"))
    assert _read(state)["outage"] is False


def test_an_answer_after_failures_clears_the_outage(state):
    assert _call(_rate_limit(), None) == "answer"
    assert _read(state) == {"outage": False, "error": None}


def test_a_broken_observer_does_not_fail_the_call(monkeypatch):
    def broken(failure):
        raise OSError("disk full")

    monkeypatch.setattr(decorators, "llm_try_observer", broken)
    assert _call(None) == "answer"
