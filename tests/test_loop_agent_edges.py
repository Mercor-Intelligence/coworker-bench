"""Two edges of the agent loop: a fatal MCP error mid-turn, and a model that keeps answering nothing."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

pytest.importorskip("langfuse")

from litellm import Choices, Message, ModelResponse
from mcp import McpError
from mcp.types import CallToolResult, ErrorData, TextContent

from coworker_bench.agent.loop_agent import main as loop
from coworker_bench.agent.models import AgentRunInput


def _calls(*names):
    return [{"id": f"call_{n}", "type": "function", "function": {"name": n, "arguments": "{}"}} for n in names]


def _agent(monkeypatch, answers, *, call_tool):
    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[{"role": "user", "content": "hi"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="m",
            orchestrator_extra_args=None,
            agent_config_values={"max_steps": 6, "max_text_only_turns": 2},
        )
    )
    answers = list(answers)
    seen = SimpleNamespace(model_calls=0)

    async def generate():
        seen.model_calls += 1
        return answers.pop(0) if answers else ModelResponse(choices=[])

    async def tools():
        agent.tools = []

    @contextlib.asynccontextmanager
    async def session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(agent, "_generate_response", generate)
    monkeypatch.setattr(agent, "_initialize_tools", tools)
    monkeypatch.setattr(loop, "open_mcp_session", session)
    monkeypatch.setattr(loop, "call_openai_tool", call_tool)
    return agent, seen


async def _ok(session, tool_call):
    return CallToolResult(content=[TextContent(type="text", text="ok")])


def _tool_results(messages) -> dict[str, str]:
    get = lambda m, k: m.get(k) if isinstance(m, dict) else getattr(m, k, None)  # noqa: E731
    return {get(m, "tool_call_id"): get(m, "content") for m in messages if get(m, "role") == "tool"}


def test_a_fatal_error_mid_turn_still_answers_every_tool_call(monkeypatch):
    async def call_tool(session, tool_call):
        if tool_call.function.name == "a":
            raise McpError(ErrorData(code=-32600, message="Session terminated"))
        return await _ok(session, tool_call)

    answer = ModelResponse(choices=[Choices(message=Message(content=None, tool_calls=_calls("a", "b")))])
    agent, _ = _agent(monkeypatch, [answer], call_tool=call_tool)
    out = asyncio.run(agent.run())
    results = _tool_results(out.messages)
    assert set(results) == {"call_a", "call_b"}, f"status={out.status}; tool results for {set(results)}"
    assert results["call_b"] == loop.NOT_CALLED_RUN_ENDED


def test_empty_model_replies_count_as_text_only_turns(monkeypatch):
    agent, seen = _agent(monkeypatch, [], call_tool=_ok)  # every answer: ModelResponse(choices=[])
    out = asyncio.run(agent.run())
    assert seen.model_calls == 2, f"{seen.model_calls} model calls, ended={out.ended}"


def test_a_tool_call_resets_the_count_of_empty_replies(monkeypatch):
    call = ModelResponse(choices=[Choices(message=Message(content=None, tool_calls=_calls("a")))])
    agent, seen = _agent(monkeypatch, [ModelResponse(choices=[]), call], call_tool=_ok)
    asyncio.run(agent.run())
    assert seen.model_calls == 4  # empty, tool call, then two empty in a row end the run
