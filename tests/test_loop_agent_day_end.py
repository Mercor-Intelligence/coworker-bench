"""The agent loop stops sending a turn's calls once one of them ends the day."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

pytest.importorskip("langfuse")

from litellm import Choices, ModelResponse

from coworker_bench.agent.loop_agent import main as loop
from coworker_bench.agent.models import AgentRunInput


def tool_call(i: int, name: str) -> dict:
    return {"id": f"call_{i}", "type": "function", "function": {"name": name, "arguments": "{}"}}


def run_one_turn(monkeypatch, names: list[str], answers: dict[str, dict]) -> tuple[loop.LoopAgent, list[str]]:
    """Play one model turn that calls `names` in order; `answers` is each tool's structured result."""
    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[{"role": "user", "content": "go"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp",
            orchestrator_model="test/model",
            orchestrator_extra_args=None,
            agent_config_values={},
        )
    )
    response = ModelResponse(
        choices=[
            Choices(
                message={
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [tool_call(i, n) for i, n in enumerate(names)],
                }
            )
        ]
    )

    async def fake_response():
        return response

    sent: list[str] = []

    async def fake_call(session, call):
        sent.append(call.function.name)
        out = answers.get(call.function.name, {"ok": True})
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(out), model_dump=dict)],
            structuredContent=out,
            isError=False,
        )

    @asynccontextmanager
    async def fake_session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(agent, "_generate_response", fake_response)
    monkeypatch.setattr(loop, "call_openai_tool", fake_call)
    monkeypatch.setattr(loop, "open_mcp_session", fake_session)
    monkeypatch.setattr(
        loop,
        "content_blocks_to_messages",
        lambda content, call_id, name, *a, **k: [
            loop.LitellmOutputMessage(role="tool", tool_call_id=call_id, name=name, content=content[0].text)
        ],
    )
    asyncio.run(agent.step())
    return agent, sent


def tool_messages(agent) -> list:
    return [m for m in agent.messages if getattr(m, "role", None) == "tool"]


def test_calls_after_sign_off_in_the_same_turn_are_not_sent(monkeypatch):
    """Calls after `sign_off` in the same turn must not be sent, so the world does not serve a mail sent after
    sign-off.
    """
    agent, sent = run_one_turn(
        monkeypatch, ["get_time", "sign_off", "mail_server_send_mail"], {"sign_off": {"status": "signed_off"}}
    )
    assert sent == ["get_time", "sign_off"]
    assert agent._finalized
    answers = tool_messages(agent)
    assert [m.tool_call_id for m in answers] == ["call_0", "call_1", "call_2"]
    assert answers[2].content == loop.DAY_OVER_NOT_CALLED


def test_calls_after_the_day_completes_in_the_same_turn_are_not_sent(monkeypatch):
    _, sent = run_one_turn(
        monkeypatch, ["await_next", "chat_server_post_message"], {"await_next": {"status": "day_complete"}}
    )
    assert sent == ["await_next"]


def test_a_turn_inside_the_day_sends_every_call(monkeypatch):
    agent, sent = run_one_turn(monkeypatch, ["mail_server_send_mail", "wait"], {})
    assert sent == ["mail_server_send_mail", "wait"]
    assert not agent._finalized
