"""A coworker turn's last try that the run end cuts off is the agent's leaving, not a lost turn."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment import boot
from coworker_bench.environment.coordinator import lifecycle, runtime
from coworker_bench.environment.coordinator.checkpoints.models import PeriodicCheckpoint
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.events.models import (
    EventDefinition,
    InvokeAgentAction,
    PhysicalTimeElapsedEventTrigger,
)
from coworker_bench.grader.health import assess
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import EVENTS_ROOT, RUN_END_PATH, TIMELINE_PATH

PROBE = Task.model_validate(json.loads((Path(__file__).parent / "fixtures/probe/task.manifest.json").read_text()))
START, END = "2027-01-05T08:00:00+00:00", "2027-01-05T17:00:00+00:00"


async def healthy(event_id, action, completion_id):
    await asyncio.sleep(0.3)
    return "completed", {}


async def failing(event_id, action, completion_id):
    await asyncio.sleep(0.3)
    raise runtime.CoworkerTurnFailed("provider error on both attempts", took_inbox=False)


def _run(tmp_path, monkeypatch, turn, *, leave_mid_turn: bool):
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(tmp_path / "logs"))
    monkeypatch.setattr(boot, "QUIESCE_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"x"))
    c = runtime.Coordinator(root=tmp_path / "coordinator")
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
        deliveries=None,
        checkpoints=[],
        events=[],
    )
    monkeypatch.setattr(c.store.config, "read", lambda: config)
    c.store.clock.configure("virtual", START, END)
    c.store.completions.add(
        label="e1:first",
        fire_at=START,
        event_id="e1",
        action=InvokeAgentAction(action_id="e1:first", actor_id="bob_vca", timeout_seconds=60),
    )
    monkeypatch.setattr(c, "_run_coworker_wake", turn)
    runtime.set_coordinator_for_tests(c)

    async def go():
        async def agents_wait():
            async with c.working():
                await c._fire_due_completions()

        call = asyncio.create_task(agents_wait())
        if leave_mid_turn:
            await asyncio.sleep(0.1)
        else:
            await call
        await boot.write_final_snapshot("timeout")
        await call

    try:
        asyncio.run(go())
    finally:
        runtime.set_coordinator_for_tests(None)
    end = (c.store.root / runtime.RUN_END_FILENAME).read_bytes()
    timeline = c.store.observations.timeline.path.read_bytes()
    return c, assess(PROBE, Run({RUN_END_PATH: end, TIMELINE_PATH: timeline}))


def _outcomes(c) -> list[str]:
    return [ev.outcome for ev in c.store.observations.timeline.read() if ev.kind == "wake_outcome"]


def test_a_turn_in_flight_that_finishes_leaves_the_run_ok(tmp_path, monkeypatch):
    _, health = _run(tmp_path, monkeypatch, healthy, leave_mid_turn=True)
    assert health.verdict == "OK", health.reasons


@pytest.mark.parametrize("leave_mid_turn", [True, False], ids=["fails-after-the-run-end", "fails-before-it"])
def test_a_last_try_the_run_end_cut_off_leaves_the_run_ok(tmp_path, monkeypatch, leave_mid_turn):
    c, health = _run(tmp_path, monkeypatch, failing, leave_mid_turn=leave_mid_turn)
    assert health.verdict == "OK", f"{health.verdict}: {health.reasons}; lost {health.lost_turns}"
    assert health.lost_turns == {}
    assert _outcomes(c) == ["retry_after_backoff", lifecycle.RUN_ENDED]
    assert not any(p.backoff_retry for p in c.store.completions.read().pending)


@pytest.mark.parametrize("leave_mid_turn", [True, False], ids=["fails-after-the-run-end", "fails-before-it"])
def test_an_event_move_whose_last_try_is_cut_off_by_run_end_leaves_the_run_ok(tmp_path, monkeypatch, leave_mid_turn):
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(tmp_path / "logs"))
    monkeypatch.setattr(boot, "QUIESCE_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"x"))
    c = runtime.Coordinator(root=tmp_path / "coordinator")
    event = EventDefinition(
        event_id="mv-ping",
        trigger=PhysicalTimeElapsedEventTrigger(after_seconds=60),
        actions=[InvokeAgentAction(action_id="mv-ping", actor_id="bob_vca", timeout_seconds=60)],
    )
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
        deliveries=None,
        checkpoints=[],
        events=[event],
    )
    monkeypatch.setattr(c.store.config, "read", lambda: config)
    c.store.clock.configure("virtual", START, END)
    c.store.observations.physical_time.reset_to_clock()
    c.store.clock.advance(120)

    async def failing_event_action(event_id, action, completion_id=None):
        await asyncio.sleep(0.3)
        raise runtime.CoworkerTurnFailed("provider error on both attempts", took_inbox=False)

    monkeypatch.setattr(c, "_run_agent_action", failing_event_action)
    runtime.set_coordinator_for_tests(c)

    async def go():
        async def agents_wait():
            async with c.working():
                await c._check_for_event_occurrences(PeriodicCheckpoint(), config.events)

        call = asyncio.create_task(agents_wait())
        if leave_mid_turn:
            await asyncio.sleep(0.1)
        else:
            await call
        await boot.write_final_snapshot("timeout")
        await call

    try:
        asyncio.run(go())
    finally:
        runtime.set_coordinator_for_tests(None)

    end = (c.store.root / runtime.RUN_END_FILENAME).read_bytes()
    timeline = c.store.observations.timeline.path.read_bytes()
    occurrence_path = c.store.root / "event_occurrences" / "mv-ping.json"
    health = assess(
        PROBE,
        Run(
            {
                RUN_END_PATH: end,
                TIMELINE_PATH: timeline,
                EVENTS_ROOT + "mv-ping.json": occurrence_path.read_bytes(),
            }
        ),
    )
    assert health.verdict == "OK", f"{health.verdict}: {health.reasons}; lost {health.lost_turns}"
    assert health.lost_turns == {}
    occurrence = c.store.event_occurrences.read("mv-ping")
    [dispatch] = occurrence.dispatches
    assert dispatch.status == "skipped"
    assert dispatch.output == {"reason": lifecycle.RUN_ENDED}
    assert _outcomes(c) == ["retry_after_backoff", lifecycle.RUN_ENDED]
    assert not any(p.backoff_retry for p in c.store.completions.read().pending)
