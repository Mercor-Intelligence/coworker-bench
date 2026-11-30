"""A coworker turn's last step ends the run only if it really made its reply."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

pytest.importorskip("langfuse")

from litellm import Choices, Message, ModelResponse
from litellm.exceptions import Timeout
from mcp.types import CallToolResult, TextContent

from coworker_bench.agent.loop_agent import main as loop
from coworker_bench.agent.models import AgentRunInput

FINAL_STEP = {"tools": ["reply"], "message": "Reply now."}


def _tool_call(name: str):
    return {"id": f"call_{name}", "type": "function", "function": {"name": name, "arguments": "{}"}}


def _answer(*, text: str | None = None, call: str | None = None):
    message = Message(content=text, tool_calls=[_tool_call(call)] if call else None)
    return ModelResponse(choices=[Choices(message=message)])


def _run(monkeypatch, answers: list, *, max_steps: int = 2, refused: bool = False):
    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[{"role": "user", "content": "hi"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="m",
            orchestrator_extra_args=None,
            agent_config_values={"max_steps": max_steps, "final_step": FINAL_STEP, "max_text_only_turns": 3},
        )
    )
    answers = list(answers)

    async def generate():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def no_tools():
        agent.tools = [{"type": "function", "function": {"name": n}} for n in ("reply", "read")]

    async def call_tool(session, tool_call):
        if refused:  # the world refused the verb: an error result, nothing went out
            return CallToolResult(content=[TextContent(type="text", text="item must be 1..2.")], isError=True)
        return CallToolResult(content=[TextContent(type="text", text="ok")])

    @contextlib.asynccontextmanager
    async def session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(agent, "_generate_response", generate)
    monkeypatch.setattr(agent, "_initialize_tools", no_tools)
    monkeypatch.setattr(loop, "open_mcp_session", session)
    monkeypatch.setattr(loop, "call_openai_tool", call_tool)
    return asyncio.run(agent.run())


def test_a_final_step_that_replies_ends_the_run():
    with pytest.MonkeyPatch.context() as mp:
        out = _run(mp, [_answer(call="read"), _answer(call="reply")])
    assert (out.status, out.ended) == ("completed", "stopped")


@pytest.mark.parametrize(
    "last",
    [
        Timeout(message="slow", model="m", llm_provider="p"),
        _answer(text="I will get back to you."),
        _answer(call="read"),
    ],
    ids=["model timed out", "text only", "another tool"],
)
def test_a_final_step_that_does_not_reply_is_not_finished(last):
    """The last step must not always mark the run finished. A turn that never made its reply must
    not be recorded as completed, so it can run again."""
    with pytest.MonkeyPatch.context() as mp:
        out = _run(mp, [_answer(call="read"), last])
    assert (out.status, out.ended) == ("failed", "step_cap")


def test_a_final_step_whose_reply_was_refused_is_not_finished():
    """A refused reply is an error, not an ordinary tool result, so the turn must not count as answered or be
    recorded completed when nothing went out.
    """
    with pytest.MonkeyPatch.context() as mp:
        out = _run(mp, [_answer(call="read"), _answer(call="reply")], refused=True)
    assert (out.status, out.ended) == ("failed", "step_cap")
