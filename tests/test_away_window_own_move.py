"""A coworker's own move inside an away window does not read the mail the window is holding."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest
from envelopes import result, sent_envelope

pytest.importorskip("fastmcp")


from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.agents.models import AgentRunRecord
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import DeliveriesConfig, DeliverySpace
from coworker_bench.environment.coordinator.events.models import InvokeAgentAction

START = "2027-01-05T07:30:00+00:00"
END = "2027-01-05T17:00:00+00:00"


def _at(hhmm: str) -> datetime:
    return datetime.fromisoformat(f"2027-01-05T{hhmm}:00+00:00")


@pytest.fixture
def bob(tmp_path, monkeypatch):
    """Bob is away 08:00-09:00. The target mails him at 08:05; his own move comes due at 08:30."""
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    deliveries = DeliveriesConfig(
        spaces=[DeliverySpace(id="bob-inbox", app="mail", kind="mailbox", members=["bob_vca"])],
        emails={"bob_vca": "bob@x.com"},
        wake_delay_seconds=30,
        away_windows={"bob_vca": [(_at("08:00"), _at("09:00"))]},
    )
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={"bob_vca": SimpleNamespace(actor_id="bob_vca")},
        deliveries=deliveries,
        checkpoints=[],
        events=[],
    )
    monkeypatch.setattr(coordinator.store.config, "read", lambda: config)
    coordinator.store.clock.configure("virtual", START, END)
    coordinator._started = True
    seen: list[dict] = []

    async def turn(vca, action, event_id, completion_id, arrivals=None):
        seen.append(
            {
                "at": coordinator.store.clock.now().strftime("%H:%M"),
                "event": event_id,
                "mail": "Quarterly" in (action.directive or "") or "Quarterly" in (arrivals or ""),
            }
        )
        return AgentRunRecord(run_id="run_x", status="completed", started_at="t", completed_at="t")

    monkeypatch.setattr(coordinator, "_run_coworker_turn", turn)
    return coordinator, seen


async def _day(coordinator):
    coordinator.store.clock.advance(35 * 60)  # 08:05, inside the window
    await coordinator.record_tool_call(
        tool_name="mail_server_send_mail",
        actor_id="target_agent",
        arguments={
            "input": {"subject": "Quarterly numbers", "body": "Quarterly numbers please", "to": ["bob@x.com"]},
            "resolved_recipients": ["bob@x.com"],
        },
        result=result(sent_envelope("<m1@x>", ["bob@x.com"])),
    )
    coordinator.store.clock.advance(25 * 60)  # 08:30, still inside the window
    await coordinator._run_agent_action(
        "bob_move", InvokeAgentAction(action_id="mv", actor_id="bob_vca", directive="Do your move.")
    )
    coordinator.store.clock.advance(31 * 60)  # 09:01, the window is over
    await coordinator._settle()


def test_the_move_in_the_window_does_not_take_the_held_mail(bob):
    coordinator, seen = bob
    asyncio.run(_day(coordinator))
    move = next(t for t in seen if t["event"] == "bob_move")
    assert move["at"] == "08:30" and move["mail"] is False, seen


def test_the_window_end_wake_still_delivers_the_mail(bob):
    coordinator, seen = bob
    asyncio.run(_day(coordinator))
    wake = [t for t in seen if t["event"].startswith("delivery:")]
    assert [t["mail"] for t in wake] == [True], seen
    outcomes = [e.outcome for e in coordinator.store.observations.timeline.read() if e.kind == "wake_outcome"]
    assert "empty_wake_skipped" not in outcomes


def test_a_move_outside_any_window_still_takes_its_inbox(bob):
    coordinator, seen = bob

    async def day():
        coordinator.store.clock.advance(35 * 60)
        await coordinator.record_tool_call(
            tool_name="mail_server_send_mail",
            actor_id="target_agent",
            arguments={
                "input": {"subject": "Quarterly numbers", "body": "Quarterly numbers please", "to": ["bob@x.com"]},
                "resolved_recipients": ["bob@x.com"],
            },
            result=result(sent_envelope("<m1@x>", ["bob@x.com"])),
        )
        coordinator.store.clock.advance(115 * 60)  # 10:00, window over; the wake is still pending
        await coordinator._run_agent_action(
            "bob_move", InvokeAgentAction(action_id="mv", actor_id="bob_vca", directive="Do your move.")
        )

    asyncio.run(day())
    move = next(t for t in seen if t["event"] == "bob_move")
    assert move["mail"] is True, seen
