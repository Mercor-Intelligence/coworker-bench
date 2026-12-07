"""The agent loop says how its run ended: an outage, a model error and a crash are three things."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import httpx
import pytest

pytest.importorskip("langfuse")

from litellm import Choices, Message, ModelResponse
from litellm.exceptions import (
    BadRequestError,
    ContextWindowExceededError,
    RateLimitError,
)
from mcp import McpError
from mcp.types import CallToolResult, ErrorData, TextContent

from coworker_bench.agent.loop_agent import main as loop
from coworker_bench.agent.models import AgentRunInput
from coworker_bench.agent.utils.decorators import last_llm_failure_ctx


def _run(
    monkeypatch,
    generate,
    *,
    timeout: float = 30,
    call_tool=None,
    closing_error: Exception | None = None,
    slow_close: bool = False,
):
    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[{"role": "user", "content": "hi"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="m",
            orchestrator_extra_args=None,
            agent_config_values={"timeout": timeout, "max_steps": 3},
        )
    )

    async def no_tools():
        agent.tools = []

    @contextlib.asynccontextmanager
    async def session(client):
        try:
            yield SimpleNamespace(session=None)
            if slow_close:
                await asyncio.sleep(60)  # still closing when the run's time runs out
        except asyncio.CancelledError:
            if closing_error is None:
                raise
            raise closing_error from None

    monkeypatch.setattr(agent, "_generate_response", generate)
    monkeypatch.setattr(agent, "_initialize_tools", no_tools)
    monkeypatch.setattr(loop, "open_mcp_session", session)
    if call_tool is not None:
        monkeypatch.setattr(loop, "call_openai_tool", call_tool)
    return asyncio.run(agent.run())


def test_a_provider_outage_that_runs_the_clock_out_is_an_outage(monkeypatch):
    """A provider outage that runs the clock out must end as an outage, not `timeout`, which the grader charges
    to the agent as running out of time.
    """

    async def provider_down():
        last_llm_failure_ctx.set(RateLimitError("rate limited", llm_provider="p", model="m"))
        await asyncio.sleep(60)  # the retry ladder, still waiting when the run's time runs out

    out = _run(monkeypatch, provider_down, timeout=0.3)
    assert (out.status, out.ended) == ("error", "outage")


def test_an_agent_that_simply_runs_out_of_time_still_times_out(monkeypatch):

    async def slow():
        await asyncio.sleep(60)

    assert _run(monkeypatch, slow, timeout=0.3).ended == "timeout"


def test_a_model_side_error_is_an_error_not_a_crash(monkeypatch):
    """A model-side error must end as `error`, not `crash`, which voids the run. Filling its context window is
    the agent's own failure.
    """

    async def context_full():
        raise ContextWindowExceededError("context window exceeded", model="m", llm_provider="p")

    out = _run(monkeypatch, context_full)
    assert (out.status, out.ended) == ("failed", "error")


def test_a_timeout_error_from_inside_a_step_is_not_the_run_timing_out(monkeypatch):
    """A TimeoutError from inside a step must not be read as the run's deadline, so the run must not end
    `timeout` at 0 seconds.
    """

    async def inner_timeout():
        raise TimeoutError("inner")

    out = _run(monkeypatch, inner_timeout)
    assert out.limit is None and out.ended != "timeout"


def _calls(*names):
    calls = [
        {"id": f"c{i}", "type": "function", "function": {"name": n, "arguments": "{}"}} for i, n in enumerate(names)
    ]

    async def generate():
        return ModelResponse(choices=[Choices(message=Message(content=None, tool_calls=calls))])

    return generate


def test_a_dead_world_session_is_still_a_crash(monkeypatch):

    async def dead(session, tool_call):
        raise McpError(ErrorData(code=-32600, message="Session terminated"))

    assert _run(monkeypatch, _calls("read"), call_tool=dead).ended == "crash"


def test_an_error_after_signing_off_does_not_undo_the_sign_off(monkeypatch):

    async def world(session, tool_call):
        if tool_call.function.name == "sign_off":
            return CallToolResult(
                content=[TextContent(type="text", text="ok")], structuredContent={"status": "signed_off"}
            )
        raise McpError(ErrorData(code=-32600, message="Session terminated"))

    out = _run(monkeypatch, _calls("sign_off", "read"), call_tool=world)
    assert (out.status, out.ended) == ("completed", "stopped")


def _raises(error):
    async def generate():
        raise error

    return generate


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("SSE stream ended with an error event"),
        ValueError("could not parse the model's response"),
        httpx.HTTPStatusError(
            "not found",
            request=httpx.Request("POST", "http://p/v1"),
            response=httpx.Response(404, request=httpx.Request("POST", "http://p/v1")),
        ),
    ],
    ids=["sse-drop", "value-error", "http-404"],
)
def test_a_failure_that_is_not_the_models_is_still_a_crash(monkeypatch, error):
    """Every exception the provider check did not call retryable was booked as the model's error and graded. A
    dropped stream, a parse bug or a wrong endpoint is not the model's failure: the run measures nothing and
    stays a crash.
    """
    out = _run(monkeypatch, _raises(error))
    assert out.ended == "crash" and out.fault is None


def test_a_request_the_model_api_rejects_for_its_length_is_an_error(monkeypatch):
    rejected = BadRequestError("prompt is too long: 210000 tokens > 200000 maximum", model="m", llm_provider="p")
    assert _run(monkeypatch, _raises(rejected)).ended == "error"


@pytest.mark.parametrize(
    "text",
    [
        "max_tokens: unsupported parameter for this model",
        "Invalid value for 'context_management': unknown field",
        "token is not a valid API key format",
    ],
    ids=["max-tokens-param", "context-field", "token-auth"],
)
def test_a_rejected_setting_that_mentions_tokens_is_not_the_models_error(monkeypatch, text):
    """A rejected request whose message holds "token" or "context" must not be booked as the model's failure
    and graded. A request the API refused for a setting is ours, not the agent's: it is not graded as an
    error (it ends as a provider fault, which voids the run).
    """
    rejected = BadRequestError(text, model="m", llm_provider="p")
    out = _run(monkeypatch, _raises(rejected))
    assert out.ended != "error" and out.fault != "model"


@pytest.mark.parametrize(
    "text",
    [
        "This model's maximum context length is 128000 tokens. However, your messages resulted in 130000 tokens.",
        "input length and max_tokens exceed context limit: 190000 + 20000 > 200000",
        "Request too large: the prompt has too many tokens",
        "prompt is too long: 210000 tokens > 200000 maximum",
        "The input token count exceeds the maximum number of tokens allowed (1048576).",
        "Error code: 400 - {'error': {'code': 'context_length_exceeded'}}",
        "input too long for model",
    ],
    ids=[
        "openai-context",
        "anthropic-limit",
        "too-many-tokens",
        "prompt-too-long",
        "gemini-token-count",
        "openai-code",
        "input-too-long",
    ],
)
def test_a_conversation_too_long_for_the_model_is_an_error(monkeypatch, text):
    rejected = BadRequestError(text, model="m", llm_provider="p")
    assert _run(monkeypatch, _raises(rejected)).ended == "error"


def test_a_throttle_that_mentions_tokens_is_still_retried():
    """The retry predicate must not match on the message of any exception. A rate limit saying "Too many
    tokens, please wait" must still go through the backoff ladder, not end the run as an outage. Only a
    rejected request can be a full context window.
    """
    from coworker_bench.agent.utils.llm import _should_skip_retry

    throttle = RateLimitError("Too many tokens, please wait before trying again.", model="m", llm_provider="bedrock")
    assert _should_skip_retry(throttle) is False
    full = BadRequestError(
        "The input token count exceeds the maximum number of tokens allowed.", model="m", llm_provider="gemini"
    )
    assert _should_skip_retry(full) is True


async def _a_call_still_running(session, tool_call):
    await asyncio.sleep(60)


@pytest.mark.parametrize(
    "closing_error",
    [
        httpx.ConnectError("the relay exited with code 137"),
        httpx.ReadTimeout("the relay's request timed out"),
        RuntimeError("Client is not connected"),
    ],
)
def test_a_run_whose_time_runs_out_mid_tool_call_times_out(monkeypatch, closing_error):
    """The deadline cancels the turn mid tool call, and closing that call's session raises its own error. The
    run ran out of time, so it must end `timeout`, not `outage` (no reward, rerun) or `crash` (void).
    """

    out = _run(
        monkeypatch,
        _calls("wait"),
        timeout=0.3,
        call_tool=_a_call_still_running,
        closing_error=closing_error,
    )
    assert (out.status, out.ended, out.limit, out.fault) == ("failed", "timeout", "timeout", None)


def test_a_signed_off_run_whose_time_runs_out_while_its_session_closes_stays_completed(monkeypatch):
    """The day ended on the turn's sign-off; the deadline then hits while that turn's session closes, and the
    close raises. The run finished its day, so it must not be graded as running out of time.
    """

    async def sign_off(session, tool_call):
        return CallToolResult(content=[TextContent(type="text", text="ok")], structuredContent={"status": "signed_off"})

    out = _run(
        monkeypatch,
        _calls("sign_off"),
        timeout=0.3,
        call_tool=sign_off,
        closing_error=httpx.ConnectError("the relay exited with code 137"),
        slow_close=True,
    )
    assert (out.status, out.ended, out.limit) == ("completed", "stopped", None)
