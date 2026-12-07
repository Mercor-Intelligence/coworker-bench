"""Away windows in the world:"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from envelopes import sent_summary

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import DeliveriesConfig, DeliverySpace
from coworker_bench.environment.coordinator.events.models import (
    EventDefinition,
    InvokeAgentAction,
    PhysicalTimeElapsedEventTrigger,
)

START = "2027-01-05T09:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"
BOB = "bob@x.com"


def _at(hhmm: str) -> datetime:
    return datetime.fromisoformat(f"2027-01-05T{hhmm}:00+00:00")


def _world(tmp_path, monkeypatch, windows: bool):
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    away = {"bob_vca": [(_at(a), _at(b)) for a, b in (("09:00", "09:30"), ("10:00", "10:30"), ("11:00", "11:30"))]}
    deliveries = DeliveriesConfig(
        spaces=[DeliverySpace(id="bob-inbox", app="mail", kind="mailbox", members=["bob_vca"])],
        emails={"bob_vca": BOB},
        wake_delay_seconds=300,
        **({"away_windows": away} if windows else {}),
    )
    back = EventDefinition(
        event_id="bob_back",
        trigger=PhysicalTimeElapsedEventTrigger(after_seconds=1800),
        actions=[InvokeAgentAction(action_id="back", actor_id="bob_vca", directive="Back.")],
    )
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
        deliveries=deliveries,
        checkpoints=[],
        events=[back] if windows else [],
    )
    monkeypatch.setattr(coordinator.store.config, "read", lambda: config)
    coordinator.store.clock.configure("virtual", START, END)
    coordinator.store.observations.physical_time.reset_to_clock()  # the move's 30 minutes count from 09:00
    coordinator._started = True
    woke: list[tuple[str, str, int]] = []

    async def turn(event_id, action, completion_id=None):
        kind = action.action_id.split("_")[0]
        # A delivery wake attends every delivery due at its instant; Bob's own move attends none.
        held = [
            r
            for r in coordinator.store.observations.deliveries.read()
            if kind == "delivery" and r.woke and datetime.fromisoformat(r.due_at) == coordinator.store.clock.now()
        ]
        woke.append((coordinator.store.clock.now().strftime("%H:%M"), kind, len(held)))
        return "completed", {}

    monkeypatch.setattr(coordinator, "_run_agent_action", turn)
    return coordinator, config, woke


def _mail(coordinator, config, n: int) -> list[str]:
    observation = coordinator.store.observations.tool_calls.record(
        actor_id="target_agent",
        tool_name="mail_server_send_mail",
        arguments={
            "input": {"to_email": BOB, "subject": f"Draft v{n}", "body": "see attached"},
            "resolved_recipients": [BOB],
        },
        result_summary=sent_summary(f"<m{n}@x.com>", [BOB]),
        error=None,
    )
    coordinator._process_deliveries(config, observation)
    return [datetime.fromisoformat(c.fire_at).strftime("%H:%M") for c in coordinator.store.completions.read().pending]


def _wait_until(coordinator, hhmm: str) -> None:
    while coordinator.store.clock.now() < _at(hhmm):
        coordinator.store.clock.advance(60)
        asyncio.run(coordinator._settle())


def test_without_windows_a_mail_wakes_after_the_notice_delay(tmp_path, monkeypatch):
    coordinator, config, _ = _world(tmp_path, monkeypatch, windows=False)
    assert _mail(coordinator, config, 1) == ["09:05"]


def test_away_windows_hold_wakes_until_each_window_ends(tmp_path, monkeypatch):
    coordinator, config, woke = _world(tmp_path, monkeypatch, windows=True)
    assert _mail(coordinator, config, 1) == ["09:30"]  # held to the first window's end
    assert _mail(coordinator, config, 2) == ["09:30"]  # rides along on the same wake
    _wait_until(coordinator, "09:40")
    assert _mail(coordinator, config, 3) == ["09:45"]  # between windows: the notice delay
    _wait_until(coordinator, "09:57")
    assert _mail(coordinator, config, 4) == ["10:30"]  # lands before 10:00, its delay falls inside
    _wait_until(coordinator, "11:45")  # nothing arrives in the third window
    assert woke == [("09:30", "delivery", 2), ("09:30", "back", 0), ("09:45", "delivery", 1), ("10:30", "delivery", 1)]
    assert coordinator.store.completions.read().pending == []


def test_a_mail_in_a_window_is_not_held_past_it_by_an_earlier_longer_wake(tmp_path, monkeypatch):
    """A mail at 09:40 whose notice delay (five hours) reaches past the 10:00-10:30 window wakes Bob at 14:40.
    A mail at 10:10 lands in the window and must wake him at 10:30, taking the earlier mail along; it must
    not ride on the 14:40 wake.
    """
    coordinator, config, woke = _world(tmp_path, monkeypatch, windows=True)
    config.deliveries.wake_delays["bob_vca"] = 5 * 3600
    _wait_until(coordinator, "09:40")
    assert _mail(coordinator, config, 1) == ["14:40"]
    _wait_until(coordinator, "10:10")
    assert _mail(coordinator, config, 2) == ["10:30"]  # moved earlier, still one wake
    _wait_until(coordinator, "10:30")
    assert woke[-1] == ("10:30", "delivery", 2)  # both mails attended at 10:30
    assert coordinator.store.completions.read().pending == []
