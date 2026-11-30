"""An event's coworker move that finds the coworker mid-turn runs once the coworker is free."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.checkpoints.models import (
    EventOccurrence,
    PhysicalTimeElapsedEventTriggerOccurrence,
)
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.events.models import (
    EventDefinition,
    InvokeAgentAction,
    PhysicalTimeElapsedEventTrigger,
)
from coworker_bench.grader.health import lost_turns

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"


@pytest.fixture
def bob_world(tmp_path, monkeypatch):
    """A coordinator with one coworker, Bob, and an event whose only action is a move by Bob."""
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
    event = EventDefinition(
        event_id="bob_nudges",
        trigger=PhysicalTimeElapsedEventTrigger(after_seconds=0),
        actions=[InvokeAgentAction(action_id="nudge", actor_id="bob_vca", directive="Nudge the agent.")],
    )
    coordinator.store.event_occurrences.create(
        EventOccurrence(
            event=event,
            status="running",
            occurred_at=START,
            checkpoint="periodic",
            trigger=PhysicalTimeElapsedEventTriggerOccurrence(trajectory_started_at=START, elapsed_seconds=0),
        )
    )
    return coordinator


def test_a_move_for_a_busy_coworker_is_requeued_and_runs_when_free(bob_world, monkeypatch):
    coordinator = bob_world
    with coordinator.store.agent_configs.lock("bob_vca") as got:  # Bob is mid-turn
        assert got
        asyncio.run(coordinator._run_event_actions(coordinator.store.event_occurrences.read("bob_nudges")))

    [dispatch] = coordinator.store.event_occurrences.read("bob_nudges").dispatches
    assert dispatch.status == "scheduled"
    [queued] = coordinator.store.completions.read().pending
    assert (queued.action.actor_id, queued.event_id, queued.requeue_count) == ("bob_vca", "bob_nudges", 1)

    # The locked attempt is answered by the requeue, so run health counts no lost turn.
    snapshot = SimpleNamespace(
        timeline=lambda: [e.model_dump(mode="json") for e in coordinator.store.observations.timeline.read()]
    )
    assert lost_turns(snapshot) == {}

    # Bob is free a second later: the queued move runs and settles the event's dispatch.
    ran = []

    async def turn(event_id, action, completion_id=None):
        ran.append((event_id, action.action_id))
        return "completed", {}

    monkeypatch.setattr(coordinator, "_run_agent_action", turn)
    coordinator.store.clock.advance(runtime._INVOCATION_REQUEUE_DELAY_SECONDS)
    asyncio.run(coordinator._fire_due_completions())
    assert ran == [("bob_nudges", "nudge")]
    [dispatch] = coordinator.store.event_occurrences.read("bob_nudges").dispatches
    assert dispatch.status == "completed"
