"""An event move that is cancelled mid-way is recorded as failed, not left `running` forever."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.checkpoints.models import PeriodicCheckpoint
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.events.models import (
    EventDefinition,
    InvokeAgentAction,
    PhysicalTimeElapsedEventTrigger,
)

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"


@pytest.fixture
def world(tmp_path, monkeypatch):
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    event = EventDefinition(
        event_id="bob_beat",
        trigger=PhysicalTimeElapsedEventTrigger(after_seconds=60),
        actions=[InvokeAgentAction(action_id="a", actor_id="bob_vca", directive="Go.")],
    )
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
        deliveries=None,
        checkpoints=[],
        events=[event],
    )
    monkeypatch.setattr(coordinator.store.config, "read", lambda: config)
    coordinator.store.clock.configure("virtual", START, END)
    coordinator.store.observations.physical_time.reset_to_clock()
    coordinator._started = True
    return coordinator, config


async def _cancel_mid_move(coordinator, config):
    started = asyncio.Event()

    async def slow(event_id, action, completion_id=None):
        started.set()
        await asyncio.sleep(60)

    coordinator._run_agent_action = slow
    coordinator.store.clock.advance(120)
    task = asyncio.create_task(coordinator._check_for_event_occurrences(PeriodicCheckpoint(), config.events))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_a_cancelled_move_fails_its_occurrence_and_is_recorded(world):
    coordinator, config = world
    asyncio.run(_cancel_mid_move(coordinator, config))

    occurrence = coordinator.store.event_occurrences.read("bob_beat")
    assert occurrence.status == "failed"
    [dispatch] = occurrence.dispatches
    assert dispatch.status == "failed" and "cancelled" in dispatch.error
    outcomes = [e.outcome for e in coordinator.store.observations.timeline.read() if e.kind == "wake_outcome"]
    assert outcomes == ["dispatch_error"]
