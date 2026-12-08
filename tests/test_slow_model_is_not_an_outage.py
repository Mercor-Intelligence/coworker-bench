"""One slow response is the agent's own time; a provider that does not answer is an outage."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("langfuse")

from litellm.exceptions import RateLimitError, Timeout

from coworker_bench.agent.loop_agent import main as loop
from coworker_bench.agent.models import AgentRunInput, AgentStatus
from coworker_bench.agent.utils import error, llm
from coworker_bench.agent.utils.decorators import (
    last_llm_failure_ctx,
    llm_timeouts_in_a_row_ctx,
)


def _timeout(cause: BaseException | None = None) -> Timeout:
    if cause is None:
        return Timeout("Request timed out", model="m", llm_provider="openai")
    try:
        raise cause
    except httpx.TimeoutException:
        try:
            raise Timeout("Connection timed out", model="m", llm_provider="openai")
        except Timeout as e:
            return e


def _run(monkeypatch, acompletion, timeout: float = 1.5, max_steps: int = 50):
    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[{"role": "user", "content": "hi"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="openai/m",
            orchestrator_extra_args=None,
            agent_config_values={"timeout": timeout, "max_steps": max_steps, "llm_response_timeout": 0.2},
        )
    )

    async def no_tools():
        agent.tools = []

    @contextlib.asynccontextmanager
    async def session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(agent, "_initialize_tools", no_tools)
    monkeypatch.setattr(loop, "open_mcp_session", session)
    monkeypatch.setattr(llm, "acompletion", acompletion)
    return asyncio.run(agent.run())


def test_a_single_slow_read_cut_off_by_the_deadline_is_a_timeout(monkeypatch):

    async def slow_model(**kw):
        await asyncio.sleep(kw["timeout"])  # the model is still thinking...
        raise _timeout(httpx.ReadTimeout("read timed out"))  # ...LiteLLM gives up on the read

    out = _run(monkeypatch, slow_model)
    assert (out.status, out.limit, out.fault, out.ended) == ("failed", "timeout", None, "timeout")


def test_two_timeouts_in_a_row_are_an_outage(monkeypatch):
    """Two tries that both time out with no answer between: nothing is answering. The backoff is cut to 0.1 s
    so the second try runs before the deadline.
    """
    monkeypatch.setattr("coworker_bench.agent.utils.decorators.random.uniform", lambda a, b: 0.0)
    calls = []

    async def hung_provider(**kw):
        calls.append(1)
        await asyncio.sleep(kw["timeout"])
        raise _timeout()

    real_sleep = asyncio.sleep

    async def short_sleep(delay, *a, **k):
        await real_sleep(min(delay, 0.1), *a, **k)

    monkeypatch.setattr(asyncio, "sleep", short_sleep)  # every pause, the backoff's included
    out = _run(monkeypatch, hung_provider, timeout=1.0)
    assert len(calls) >= 2
    assert (out.status, out.fault, out.ended) == ("error", "provider", "outage")


@pytest.mark.parametrize(
    "cause",
    [
        httpx.ConnectTimeout("connect timed out"),
        httpx.PoolTimeout("no free connection"),
        httpx.WriteTimeout("request body not read"),
    ],
)
def test_a_timeout_reaching_the_provider_is_an_outage(monkeypatch, cause):
    """A Timeout from connecting, from waiting for a connection or from sending the request: the provider never
    took the request.
    """

    async def unreachable(**kw):
        raise _timeout(cause)

    out = _run(monkeypatch, unreachable)
    assert (out.status, out.fault, out.ended) == ("error", "provider", "outage")
    assert error.is_provider_outage(_timeout(cause), timeouts_in_a_row=1)


def test_a_provider_that_fails_until_the_deadline_is_still_an_outage(monkeypatch):
    async def provider_down(**kw):
        raise RateLimitError("rate limited", llm_provider="openai", model="m")

    out = _run(monkeypatch, provider_down)
    assert (out.status, out.fault, out.ended) == ("error", "provider", "outage")


@pytest.mark.parametrize(
    "failure, in_a_row, outage",
    [
        (_timeout(httpx.ReadTimeout("read timed out")), 1, False),
        (_timeout(httpx.ReadTimeout("read timed out")), 2, True),
        (_timeout(httpx.ConnectTimeout("connect timed out")), 1, True),
        (_timeout(httpx.PoolTimeout("no free connection")), 1, True),
        (_timeout(httpx.WriteTimeout("request body not read")), 1, True),
        (RateLimitError("rate limited", llm_provider="openai", model="m"), 0, True),
    ],
)
def test_the_outage_rule(failure, in_a_row, outage):
    failure_token = last_llm_failure_ctx.set(failure)
    count_token = llm_timeouts_in_a_row_ctx.set(in_a_row)
    try:
        status, _ = error.timed_out_status()
    finally:
        last_llm_failure_ctx.reset(failure_token)
        llm_timeouts_in_a_row_ctx.reset(count_token)
    assert status == (AgentStatus.ERROR if outage else AgentStatus.FAILED)
    assert error.is_provider_outage(failure, timeouts_in_a_row=in_a_row) is outage


def test_an_answer_resets_the_count():
    from coworker_bench.agent.utils.decorators import with_retry

    answers = iter([_timeout(), "ok"])

    @with_retry(max_retries=3, base_backoff=0, jitter=0)
    async def call():
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    async def go():
        assert await call() == "ok"
        return llm_timeouts_in_a_row_ctx.get()

    assert asyncio.run(go()) == 0


@pytest.mark.parametrize(
    "cause",
    [
        httpx.ConnectTimeout("connect timed out"),
        httpx.ReadTimeout("read timed out"),
    ],
)
def test_exhausted_timeout_retries_end_the_run_as_outage_instead_of_step_cap(monkeypatch, cause):
    """When `generate_response` exhausts its retries on `Timeout` before the episode deadline, the loop ends
    the run as a provider outage instead of continuing to `step_cap`.
    """
    calls = []

    async def no_sleep(*a, **k):
        pass

    async def always_times_out(**kw):
        calls.append(1)
        raise _timeout(cause)

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    out = _run(monkeypatch, always_times_out, timeout=60.0, max_steps=2)
    assert (out.status, out.limit, out.fault, out.ended) == ("error", None, "provider", "outage")
    assert len(calls) == llm._MAX_RETRIES
