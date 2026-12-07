"""A slow call: the agent sees the result that arrives late, and only one call moves the clock."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import timedelta
from types import SimpleNamespace

import pytest


def _one_call_agent(monkeypatch, tool, *, tool_call_timeout=1, run_timeout=10800):
    pytest.importorskip("langfuse")
    from litellm import Choices, Message, ModelResponse

    from coworker_bench.agent.loop_agent import main as loop
    from coworker_bench.agent.models import AgentRunInput

    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[{"role": "user", "content": "hi"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="m",
            orchestrator_extra_args=None,
            agent_config_values={"tool_call_timeout": tool_call_timeout, "timeout": run_timeout},
        )
    )
    call = {"id": "c1", "type": "function", "function": {"name": "send_mail", "arguments": "{}"}}

    async def generate():
        return ModelResponse(choices=[Choices(message=Message(content=None, tool_calls=[call]))])

    @contextlib.asynccontextmanager
    async def session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(agent, "_generate_response", generate)
    monkeypatch.setattr(loop, "open_mcp_session", session)
    monkeypatch.setattr(loop, "call_openai_tool", tool)
    return agent


def test_a_result_that_arrives_just_after_the_timeout_is_kept(monkeypatch):
    """A result that arrives just after the timeout must be kept. The agent waits a grace period for the late
    result and must not discard it and say the call timed out when the world carried it out (a sent mail, a
    consumed reply).
    """
    pytest.importorskip("langfuse")
    from mcp.types import CallToolResult, TextContent

    async def slow_send(session, tool_call):
        await asyncio.sleep(2)  # past the 1 s timeout, inside the grace window
        return CallToolResult(content=[TextContent(type="text", text="Mail ID: <m1@x.com>")])

    agent = _one_call_agent(monkeypatch, slow_send)
    asyncio.run(agent.step())
    assert "Mail ID: <m1@x.com>" in str(agent.messages[-1]["content"])


def test_a_result_that_arrives_long_after_the_timeout_is_what_the_agent_sees(monkeypatch):
    """A result that arrives long after the timeout must be what the agent sees."""
    pytest.importorskip("langfuse")
    from mcp.types import CallToolResult, TextContent

    from coworker_bench.agent.utils import mcp

    # The loop gives up this long after the timeout; take it away so the test stays fast.
    monkeypatch.setattr(mcp, "TOOL_CALL_GRACE_SECONDS", 0.0, raising=False)

    async def slow_send(session, tool_call):
        await asyncio.sleep(1.5)  # three times the 0.5 s timeout
        return CallToolResult(content=[TextContent(type="text", text="Mail ID: <m1@x.com>")])

    agent = _one_call_agent(monkeypatch, slow_send, tool_call_timeout=0.5)
    asyncio.run(agent.step())
    tool_messages = [m for m in agent.messages if m.get("role") == "tool"]
    assert len(tool_messages) == 1
    assert "Mail ID: <m1@x.com>" in str(tool_messages[0]["content"])
    assert "timed out" not in str(tool_messages[0]["content"])


def test_a_call_that_never_finishes_ends_with_the_timeout_text_within_the_run_limit(monkeypatch):
    """The agent is told the call timed out, and must not then wait for it with no limit. A turn whose call
    never returns must end within the run limit, not hang until something outside the turn stops it.
    """
    pytest.importorskip("langfuse")
    from coworker_bench.agent.utils import mcp

    async def stuck(session, tool_call):
        await asyncio.Event().wait()

    monkeypatch.setattr(mcp, "TOOL_CALL_GRACE_SECONDS", 0.0, raising=False)
    agent = _one_call_agent(monkeypatch, stuck, tool_call_timeout=0.2, run_timeout=1)

    async def step_within(seconds):
        await asyncio.wait_for(agent.step(), seconds)

    asyncio.run(step_within(5))
    assert agent.messages[-1]["role"] == "tool"
    assert agent.messages[-1]["content"] == "Tool call timed out"


def test_two_waits_do_not_move_the_clock_at_once(tmp_path, monkeypatch):
    """`wait` must take a lock. A `wait` the agent gave up on must not keep settling a coworker's work while
    the agent's next `wait` advances the same clock.
    """
    pytest.importorskip("fastmcp")
    from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
    from coworker_bench.environment.coordinator.events.models import CallMCPToolAction
    from coworker_bench.environment.coordinator.runtime import Coordinator

    coordinator = Coordinator(root=tmp_path / "coordinator")
    coordinator.store.config.write(CoordinatorConfig())
    coordinator.store.clock.configure("virtual", "2027-01-04T09:00:00+00:00", "2027-01-04T18:00:00+00:00")
    start = coordinator.store.clock.now()
    coordinator.store.completions.add(
        label="slow",
        fire_at=(start + timedelta(seconds=10)).isoformat(),
        action=CallMCPToolAction(action_id="a", actor_id="bob_vca", tool_name="t", arguments={}),
    )
    clock_moved_mid_action = []

    async def slow_action(event_id, action):
        before = coordinator.store.clock.now()
        await asyncio.sleep(0.3)  # a coworker's work, in real time
        clock_moved_mid_action.append(coordinator.store.clock.now() != before)
        return {}

    monkeypatch.setattr(coordinator, "_run_direct_tool_action", slow_action)

    async def two_waits():
        first = asyncio.create_task(coordinator.wait(60))
        await asyncio.sleep(0.1)  # the first wait is mid-settle
        await coordinator.wait(60)
        await first

    asyncio.run(two_waits())
    assert clock_moved_mid_action == [False]
    assert coordinator.store.clock.now() == start + timedelta(seconds=120)


def _world_agent(monkeypatch, names):
    pytest.importorskip("langfuse")
    from litellm import Choices, Message, ModelResponse
    from mcp.types import CallToolResult, TextContent

    from coworker_bench.agent.loop_agent import main as loop
    from coworker_bench.agent.models import AgentRunInput
    from coworker_bench.agent.utils import mcp

    monkeypatch.setattr(mcp, "TOOL_CALL_GRACE_SECONDS", 0.0, raising=False)
    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[{"role": "user", "content": "hi"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="m",
            orchestrator_extra_args=None,
            agent_config_values={"tool_call_timeout": 1},
        )
    )
    calls = [
        {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": "{}"}}
        for i, name in enumerate(names)
    ]

    async def generate():
        return ModelResponse(choices=[Choices(message=Message(content=None, tool_calls=calls))])

    world_lock = asyncio.Lock()  # the coordinator's clock gate: one target call at a time
    performed: list[str] = []

    async def serve(name):
        async with world_lock:
            await asyncio.sleep(2.5 if name == "wait" else 0.1)
            performed.append(name)
        return CallToolResult(content=[TextContent(type="text", text=f"{name} done")])

    async def call_in_world(session, tool_call):
        # The world serves a request to its end even when the client stops waiting for it.
        return await asyncio.shield(asyncio.ensure_future(serve(tool_call.function.name)))

    @contextlib.asynccontextmanager
    async def session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(agent, "_generate_response", generate)
    monkeypatch.setattr(loop, "open_mcp_session", session)
    monkeypatch.setattr(loop, "call_openai_tool", call_in_world)
    asyncio.run(agent.step())
    results = {m["tool_call_id"]: str(m["content"]) for m in agent.messages if m.get("role") == "tool"}
    return results, performed


def test_a_call_after_a_slow_one_is_not_timed_while_the_world_finishes_it(monkeypatch):
    """The world serves the target's calls one at a time, so a call sent at once after a slow `wait` queues
    behind it.
    """
    results, performed = _world_agent(monkeypatch, ["wait", "send_mail"])
    assert performed == ["wait", "send_mail"]
    assert "wait done" in results["c0"]
    assert "send_mail done" in results["c1"]


def test_a_turn_ends_only_once_the_world_has_finished_its_slow_call(monkeypatch):
    """A turn must end only once the world has finished its slow call. Otherwise the next turn's first call
    queues behind it on its own timer.
    """
    _, performed = _world_agent(monkeypatch, ["wait"])
    assert performed == ["wait"]


def _run_until_the_run_limit(monkeypatch, names, history=()):
    pytest.importorskip("langfuse")
    from litellm import Choices, Message, ModelResponse

    from coworker_bench.agent.loop_agent import main as loop
    from coworker_bench.agent.models import AgentRunInput

    agent = loop.LoopAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[*history, {"role": "user", "content": "hi"}],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="m",
            orchestrator_extra_args=None,
            agent_config_values={"tool_call_timeout": 0.1, "timeout": 0.5},
        )
    )
    calls = [
        {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": "{}"}}
        for i, name in enumerate(names)
    ]

    async def generate():
        return ModelResponse(choices=[Choices(message=Message(content=None, tool_calls=calls))])

    async def no_tools():
        agent.tools = []

    async def never_returns(session, tool_call):
        await asyncio.Event().wait()

    @contextlib.asynccontextmanager
    async def session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(agent, "_generate_response", generate)
    monkeypatch.setattr(agent, "_initialize_tools", no_tools)
    monkeypatch.setattr(loop, "open_mcp_session", session)
    monkeypatch.setattr(loop, "call_openai_tool", never_returns)

    async def run_within(seconds):
        return await asyncio.wait_for(agent.run(), seconds)

    out = asyncio.run(run_within(5))
    assert out.limit == "timeout"
    return calls, [m if isinstance(m, dict) else m.model_dump() for m in out.messages]


@pytest.mark.parametrize("names", [["send_mail"], ["send_mail", "read_mail"]], ids=["one call", "two calls"])
def test_a_call_still_running_at_the_run_limit_gets_a_tool_result(monkeypatch, names):
    """A call still running at the run limit must get a tool result."""
    calls, saved = _run_until_the_run_limit(monkeypatch, names)
    asked = [c["id"] for m in saved if m.get("role") == "assistant" for c in (m.get("tool_calls") or [])]
    answered = {m["tool_call_id"]: m["content"] for m in saved if m.get("role") == "tool"}
    assert asked == [c["id"] for c in calls]
    assert answered == {c["id"]: "Tool call timed out" for c in calls}


def test_the_run_limit_fill_ignores_a_tool_result_with_the_same_id_from_an_earlier_turn(monkeypatch):
    """Only a tool result in the current turn answers a call."""
    history = [
        {"role": "user", "content": "earlier"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c0", "type": "function", "function": {"name": "read_mail", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c0", "name": "read_mail", "content": "no mail"},
    ]
    _, saved = _run_until_the_run_limit(monkeypatch, ["send_mail"], history)
    last_assistant = max(i for i, m in enumerate(saved) if m.get("role") == "assistant")
    after = [m for m in saved[last_assistant + 1 :] if m.get("role") == "tool"]
    assert [(m["tool_call_id"], m["content"]) for m in after] == [("c0", "Tool call timed out")]
