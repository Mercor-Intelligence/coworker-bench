"""A scripted coworker plays one slice per wake, and a slice is used up only once it was played."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

pytest.importorskip("langfuse")

from mcp import McpError
from mcp.types import CallToolResult, ErrorData, TextContent

from coworker_bench.agent.loop_agent import main as loop
from coworker_bench.agent.models import AgentRunInput
from coworker_bench.agent.scripted_agent.main import ScriptedAgent

SLICES = [[{"tool": "a"}], [{"tool": "b"}], [{"tool": "c"}]]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The coworker's private dir, and a stand-in world that logs each call it serves."""
    monkeypatch.setenv("VCA_FILESYSTEM_DIR", str(tmp_path))
    served: list[str] = []
    broken = SimpleNamespace(on=False, on_tool=None)

    async def call_tool(session, tool_call):
        if broken.on or tool_call.function.name == broken.on_tool:
            raise McpError(ErrorData(code=-32600, message="Session terminated"))
        served.append(tool_call.function.name)
        return CallToolResult(content=[TextContent(type="text", text="ok")])

    @contextlib.asynccontextmanager
    async def session(client):
        yield SimpleNamespace(session=None)

    monkeypatch.setattr(loop, "open_mcp_session", session)
    monkeypatch.setattr(loop, "call_openai_tool", call_tool)
    return SimpleNamespace(dir=tmp_path, served=served, broken=broken)


def _wake(values: dict):
    agent = ScriptedAgent(
        AgentRunInput(
            trajectory_id="t",
            initial_messages=[],
            mcp_gateway_url="http://127.0.0.1:1/mcp/",
            orchestrator_model="scripted",
            orchestrator_extra_args=None,
            agent_config_values={"max_steps": 5, **values},
        )
    )

    async def no_tools():
        agent.tools = []

    agent._initialize_tools = no_tools
    return asyncio.run(agent.run())


def test_each_wake_plays_the_next_slice(world):
    _wake({"slices": SLICES})
    _wake({"slices": SLICES})
    assert world.served == ["a", "b"]


def test_a_wake_that_failed_leaves_its_slice_for_the_next_wake(world):
    """A wake that failed must leave its slice for the next wake. The slice must not be used up when the
    process starts.
    """
    world.broken.on = True
    _wake({"slices": SLICES})
    world.broken.on = False
    _wake({"slices": SLICES})
    assert world.served == ["a"]


def test_a_wake_that_fails_partway_resumes_after_its_last_landed_call(world):
    """A wake that fails partway must resume after its last call that took effect. The cursor must move per
    call, so the next wake does not replay the whole slice and send the first mail twice.
    """
    slices = [[{"tool": "mail_1"}, {"tool": "mail_2"}], [{"tool": "next_slice"}]]
    world.broken.on_tool = "mail_2"
    _wake({"slices": slices})
    world.broken.on_tool = None
    _wake({"slices": slices})
    _wake({"slices": slices})
    assert world.served == ["mail_1", "mail_2", "next_slice"]


def test_a_parallel_turn_that_fails_partway_resumes_inside_the_turn(world):
    """A parallel turn that fails partway must resume inside the turn, so its first call is not made twice."""
    slices = [[[{"tool": "post_1"}, {"tool": "post_2"}]]]
    world.broken.on_tool = "post_2"
    _wake({"slices": slices})
    world.broken.on_tool = None
    _wake({"slices": slices})
    assert world.served == ["post_1", "post_2"]


def test_an_empty_slices_list_plays_nothing(world):
    """An empty slices list (`[]`, which is falsy) must play nothing. It must not fall through and play the
    whole `script` on every wake.
    """
    _wake({"slices": [], "script": [{"tool": "whole"}]})
    assert world.served == []


def test_a_torn_cursor_is_refused_not_read_as_the_first_slice(world):
    """An unreadable cursor must be refused, not read as 0, so slice 0 does not play again and its mail does
    not go out twice.
    """
    (world.dir / "script_cursor.json").write_text('{"next": 2')
    with pytest.raises(ValueError):  # the runner records the wake as failed
        _wake({"slices": SLICES})
    assert world.served == []


# A gold scripted call that errors marks the gold run broken. The call must not be counted as played
# while the next call goes out and the slice (or the gold run) ends `completed` without it, or a run
# that was not the gold would be graded as the gold.
def _erroring(world, monkeypatch, failing: str, how: str):
    async def call_tool(session, tool_call):
        if tool_call.function.name == failing:
            if how == "raise":
                raise ValueError("app crashed")
            return CallToolResult(content=[TextContent(type="text", text="Mailbox is busy")], isError=True)
        world.served.append(tool_call.function.name)
        return CallToolResult(content=[TextContent(type="text", text="ok")])

    monkeypatch.setattr(loop, "call_openai_tool", call_tool)


@pytest.mark.parametrize("how", ["error result", "raise"])
def test_a_scripted_call_that_errors_ends_the_run_as_a_crash(world, monkeypatch, how):
    _erroring(world, monkeypatch, "mail_1", how)
    out = _wake({"script": [{"tool": "mail_1"}, {"tool": "mail_2"}]})
    assert world.served == []
    assert out.ended == "crash"
    assert "scripted call mail_1 failed" in out.error


def test_a_slice_whose_call_errored_is_replayed_from_that_call(world, monkeypatch):
    slices = [[{"tool": "mail_1"}, {"tool": "mail_2"}], [{"tool": "next_slice"}]]
    _erroring(world, monkeypatch, "mail_1", "error result")
    out = _wake({"slices": slices})
    assert out.ended == "crash" and world.served == []
    _erroring(world, monkeypatch, None, "error result")
    _wake({"slices": slices})
    assert world.served == ["mail_1", "mail_2"]


def test_a_scripted_run_whose_calls_all_went_through_still_completes(world):
    out = _wake({"script": [{"tool": "a"}, {"tool": "b"}]})
    assert out.ended == "stopped" and world.served == ["a", "b"]


def test_a_probe_that_provokes_errors_on_purpose_can_play_on(world, monkeypatch):
    _erroring(world, monkeypatch, "mail_1", "error result")
    out = _wake({"script": [{"tool": "mail_1"}, {"tool": "mail_2"}], "stop_on_failed_call": False})
    assert out.ended == "stopped" and world.served == ["mail_2"]
