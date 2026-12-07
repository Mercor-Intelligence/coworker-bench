"""Once finalize writes the run end, the world is closed: the clock stays put and the agent's seat gets no
answers.
"""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("fastmcp")

from fastmcp import Client, FastMCP

from coworker_bench.environment import boot
from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.agents.models import TOOL_CALL_ACTOR_KEY
from coworker_bench.environment.coordinator.config.models import ClockConfig, CoordinatorConfig
from coworker_bench.environment.coordinator.events.models import (
    CallMCPToolAction,
    EventDefinition,
    PhysicalTimeElapsedEventTrigger,
)
from coworker_bench.environment.coordinator.middleware import CoordinatorToolCallMiddleware

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"


@pytest.fixture
def timed_world(tmp_path, monkeypatch):
    """A started world on a virtual clock with two timed events: a slow app call at 08:30 and an
    instant one at 08:45. One coworker, Bob, may still call tools."""
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(tmp_path / "logs"))
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"x"))
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    slow = EventDefinition(
        event_id="slow_830",
        trigger=PhysicalTimeElapsedEventTrigger(after_seconds=1800),
        actions=[
            CallMCPToolAction(action_id="s", actor_id="coordinator", tool_name="sheets_server_slow", arguments={})
        ],
    )
    late = EventDefinition(
        event_id="late_845",
        trigger=PhysicalTimeElapsedEventTrigger(after_seconds=2700),
        actions=[
            CallMCPToolAction(action_id="f", actor_id="coordinator", tool_name="sheets_server_fast", arguments={})
        ],
    )
    config = CoordinatorConfig(
        enabled=True, events=[slow, late], clock=ClockConfig(mode="virtual", start_time=START, end_time=END)
    )
    coordinator.store.config.write(config)
    coordinator.store.clock.configure("virtual", START, END)
    coordinator.store.observations.physical_time.reset_to_clock()
    coordinator._started = True
    runtime.set_coordinator_for_tests(coordinator)
    app = FastMCP("world")
    in_slow = asyncio.Event()
    served: list[str] = []

    @app.tool(name="sheets_server_slow")
    async def slow_tool() -> dict:
        in_slow.set()
        await asyncio.sleep(0.5)
        served.append("slow")
        return {"ok": True}

    @app.tool(name="sheets_server_fast")
    async def fast_tool() -> dict:
        served.append("fast")
        return {"ok": True}

    @app.tool(name="mail_server_send_mail")
    async def send_mail(to: str, caller_actor_id: str | None = None) -> str:
        served.append(f"send:{to}")
        return "Mail sent successfully! Mail ID: <z@x>, Recipients: 1 (x)"

    app.add_middleware(CoordinatorToolCallMiddleware())
    coordinator._mcp_proxy = app
    yield app, coordinator, in_slow, served
    runtime.set_coordinator_for_tests(None)


def test_wait_hides_internal_completion_details(timed_world):
    app, coordinator, _, _ = timed_world
    coordinator.store.completions.add(
        label="internal-completion",
        fire_at="2027-01-05T08:01:00+00:00",
        action=CallMCPToolAction(action_id="c", actor_id="coordinator", tool_name="sheets_server_fast", arguments={}),
    )

    async def go():
        async with Client(app) as client:
            return await client.call_tool("wait", {"seconds": 60})

    answer = asyncio.run(go())
    expected = {"now": "2027-01-05T08:01:30+00:00", "advanced_seconds": 60}
    assert answer.structured_content == expected
    assert json.loads(answer.content[0].text) == expected
    assert any(
        entry.kind == "completion_due" and entry.label == "internal-completion"
        for entry in coordinator.store.observations.timeline.read()
    )


def test_no_event_fires_after_the_recorded_run_end(timed_world):
    """No event may fire after the recorded run end. An abandoned `wait` that goes on to 09:00 must
    not fire the 08:45 event after a run end at 08:30."""
    app, coordinator, in_slow, served = timed_world

    async def go():
        async with Client(app) as client:
            waiting = asyncio.create_task(client.call_tool("wait", {"seconds": 3600}))
            await in_slow.wait()  # the agent's timeout lands mid-wait
            await boot.write_final_snapshot(ended="timeout")
            return await waiting

    answer = asyncio.run(go())
    end = json.loads((coordinator.store.root / runtime.RUN_END_FILENAME).read_text())
    assert end["at"] == "2027-01-05T08:30:00+00:00"
    assert coordinator.store.clock.now().isoformat() == end["at"]
    assert served == ["slow"]
    assert "late_845" not in coordinator.store.event_occurrences.event_ids()
    assert answer.structured_content["status"] == "day_complete"


def test_a_call_from_the_agent_during_finalize_is_refused(timed_world, monkeypatch):
    """A write that arrives while the snapshot is being taken must be refused and not recorded."""
    app, coordinator, _, served = timed_world
    real_finish = coordinator.finish_actions
    answers = []

    async def finish_then_late_call():
        async with Client(app) as client:  # e.g. a process the agent's code left running
            answers.append(await client.call_tool("mail_server_send_mail", {"to": "dana"}, raise_on_error=False))
            answers.append(await client.call_tool("get_time", {}, raise_on_error=False))
        await real_finish()

    monkeypatch.setattr(coordinator, "finish_actions", finish_then_late_call)
    asyncio.run(boot.write_final_snapshot(ended="step_cap"))
    assert served == []
    assert all(a.is_error and "run has ended" in a.content[0].text for a in answers)
    assert not [c for c in coordinator.store.observations.tool_calls.read() if c.tool_name == "mail_server_send_mail"]


def test_world_actions_still_run_after_the_run_end(timed_world):
    """The world's own calls are not the agent's: a scripted action still lands while finalize runs."""
    app, coordinator, _, served = timed_world
    coordinator.record_run_end("stopped")

    async def go():
        async with Client(app) as client:
            await client.call_tool("sheets_server_fast", {}, meta={TOOL_CALL_ACTOR_KEY: "coordinator"})

    asyncio.run(go())
    assert served == ["fast"]


def test_the_clock_does_not_move_once_closed(timed_world):
    _, coordinator, _, _ = timed_world
    coordinator.record_run_end("timeout")
    out = asyncio.run(coordinator.wait(3600))
    assert out["advanced_seconds"] == 0
    assert coordinator.store.clock.now().isoformat() == START
    assert asyncio.run(coordinator.await_next())["reason"] == "run_ended"
    assert coordinator.store.clock.now().isoformat() == START


@pytest.mark.parametrize("horizon", [END, None])
def test_await_next_reports_run_ended_when_the_world_closes_while_it_settles(tmp_path, horizon):
    """A close that happens inside the settle must make await_next answer `run_ended`, not `idle` or
    `event`."""
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    coordinator.store.config.write(
        CoordinatorConfig(
            enabled=True, events=[], clock=ClockConfig(mode="virtual", start_time=START, end_time=horizon)
        )
    )
    coordinator.store.clock.configure("virtual", START, horizon)
    coordinator.store.observations.physical_time.reset_to_clock()
    coordinator._started = True
    real_settle = coordinator._settle

    async def settle_then_close():
        out = await real_settle()
        coordinator._closed = True  # finalize lands while the settle runs
        return out

    coordinator._settle = settle_then_close
    out = asyncio.run(coordinator.await_next())
    assert out["status"] == "day_complete"
    assert out["reason"] == "run_ended"
