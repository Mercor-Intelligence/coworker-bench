"""A cancelled coworker turn is stopped, and a cancelled dispatch leaves a record of what it lost."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.events.models import InvokeAgentAction
from coworker_bench.grader.health import lost_turns

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"


@pytest.fixture
def bob_world(tmp_path, monkeypatch):
    """A coordinator with one coworker, Bob, whose turn is a process that sleeps."""
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
        deliveries=None,
        checkpoints=[],
        events=[],
    )
    monkeypatch.setattr(coordinator.store.config, "read", lambda: config)
    coordinator.store.clock.configure("virtual", START, END)
    monkeypatch.setattr(runtime, "get_agents_cwd", lambda: str(tmp_path))
    monkeypatch.setattr(
        coordinator.store.agent_configs,
        "prepare_agent_run",
        lambda **kw: ([sys.executable, "-c", "import time; time.sleep(30)"], dict(os.environ)),
    )
    return coordinator


def _alive(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    os.killpg(pid, signal.SIGKILL)  # do not leave it behind if the test fails
    return True


def test_a_cancelled_turn_stops_its_process_and_records_it_failed(bob_world, monkeypatch):
    coordinator = bob_world
    spawned: list[dict] = []
    real_timeline = coordinator._timeline
    monkeypatch.setattr(
        coordinator,
        "_timeline",
        lambda kind, **f: (spawned.append(f) if kind == "vca_spawn" else None, real_timeline(kind, **f)),
    )
    vca = SimpleNamespace(actor_id="bob_vca")
    action = InvokeAgentAction(action_id="a", actor_id="bob_vca", timeout_seconds=600)

    async def go():
        turn = asyncio.create_task(coordinator._run_coworker_turn(vca, action, "e", None))
        while not spawned:
            await asyncio.sleep(0.01)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        await asyncio.sleep(0.2)

    asyncio.run(go())
    assert not _alive(spawned[0]["pid"]), "the coworker's process group is still running"
    run_dir = coordinator.store.agent_configs.agent_configs_dir / "bob_vca"
    [record] = [json.loads(p.read_text()) for p in run_dir.rglob("run.json")]
    assert record["status"] == "failed"
    assert record["completed_at"]


def test_a_cancelled_dispatch_records_the_completions_it_claimed(bob_world, monkeypatch):
    coordinator = bob_world
    coordinator.store.completions.add(
        label="e:a", fire_at=START, event_id="e", action=InvokeAgentAction(action_id="a", actor_id="bob_vca")
    )
    started = asyncio.Event()

    async def slow(completion):
        started.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(coordinator, "_dispatch_completion", slow)

    async def go():
        task = asyncio.create_task(coordinator._fire_due_completions())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    timeline = [e.model_dump(mode="json") for e in coordinator.store.observations.timeline.read()]
    assert [e["label"] for e in timeline if e.get("outcome") == "dispatch_error"] == ["e:a"]
    assert lost_turns(SimpleNamespace(timeline=lambda: timeline)) == {"dispatch_error": 1}


def test_a_turn_cancelled_before_its_process_starts_is_recorded_failed(bob_world, monkeypatch):
    """A cancel while the process is being started must not leave run.json `running` or let the timeline say
    the turn spawned. The turn must be recorded as failed.
    """
    coordinator = bob_world
    starting = asyncio.Event()

    async def slow_start(*args, **kwargs):
        starting.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(runtime.asyncio, "create_subprocess_exec", slow_start)
    vca = SimpleNamespace(actor_id="bob_vca")
    action = InvokeAgentAction(action_id="a", actor_id="bob_vca", timeout_seconds=600)

    async def go():
        turn = asyncio.create_task(coordinator._run_coworker_turn(vca, action, "e", None))
        await starting.wait()
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn

    asyncio.run(go())
    run_dir = coordinator.store.agent_configs.agent_configs_dir / "bob_vca"
    [record] = [json.loads(p.read_text()) for p in run_dir.rglob("run.json")]
    assert record["status"] == "failed"
    assert record["completed_at"]
    [exit_] = [e for e in coordinator.store.observations.timeline.read() if e.kind == "vca_exit"]
    assert (exit_.status, exit_.outcome) == ("failed", "cancelled_before_spawn")


def test_a_turn_cancelled_while_its_timeout_is_cleaned_up_is_recorded_as_spawned(bob_world, monkeypatch):
    """A cancel that lands while a timed-out process is being stopped: the process did start, so the exit must
    say so (an exit marked not spawned is skipped when turns are read back).
    """
    coordinator = bob_world
    monkeypatch.setattr(runtime, "_KILL_GRACE_SECONDS", 0)
    stopping = asyncio.Event()
    pids: list[int] = []
    real_killpg = runtime.os.killpg

    def slow_kill(pid, sig):  # leave the process running, so the cleanup's wait is still pending
        pids.append(pid)
        stopping.set()

    monkeypatch.setattr(runtime.os, "killpg", slow_kill)
    vca = SimpleNamespace(actor_id="bob_vca")
    action = InvokeAgentAction(action_id="a", actor_id="bob_vca", timeout_seconds=1)

    async def go():
        turn = asyncio.create_task(coordinator._run_coworker_turn(vca, action, "e", None))
        await stopping.wait()
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn

    try:
        asyncio.run(go())
    finally:
        for pid in pids:
            try:
                real_killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    [exit_] = [e for e in coordinator.store.observations.timeline.read() if e.kind == "vca_exit"]
    assert (exit_.status, exit_.outcome) == ("failed", "spawned")
    assert exit_.error == "Cancelled before the turn finished"
