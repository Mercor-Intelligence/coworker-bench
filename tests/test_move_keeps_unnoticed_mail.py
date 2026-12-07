"""A coworker's own move leaves mail the coworker has not noticed yet unread, so that mail's wake answers it.

A coworker notices mail after its notice delay. A move of its own that comes due inside that delay shows
the mail beside its line, but the move is told to send its line and stop. If it marked the mail read, the
wake due for the mail would find nothing and the mail would never be answered.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from envelopes import result, sent_envelope

pytest.importorskip("fastmcp")


from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.agents.models import AgentRunRecord
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import DeliveriesConfig, DeliverySpace
from coworker_bench.environment.coordinator.events.models import InvokeAgentAction

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"


@pytest.fixture
def bob(tmp_path, monkeypatch):
    """Bob notices mail 30 minutes after it lands."""
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    deliveries = DeliveriesConfig(
        spaces=[DeliverySpace(id="bob-inbox", app="mail", kind="mailbox", members=["bob_vca"])],
        emails={"bob_vca": "bob@x.com"},
        wake_delays={"bob_vca": 30 * 60},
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


async def _mail_bob(coordinator):
    await coordinator.record_tool_call(
        tool_name="mail_server_send_mail",
        actor_id="target_agent",
        arguments={
            "input": {"subject": "Quarterly numbers", "body": "Quarterly numbers please", "to": ["bob@x.com"]},
            "resolved_recipients": ["bob@x.com"],
        },
        result=result(sent_envelope("<m1@x>", ["bob@x.com"])),
    )


async def _move(coordinator):
    await coordinator._run_agent_action(
        "bob_move", InvokeAgentAction(action_id="mv", actor_id="bob_vca", directive="Post the standup note.")
    )


async def _day(coordinator):
    coordinator.store.clock.advance(5 * 60)  # 08:05: the target mails Bob, who notices it at 08:35
    await _mail_bob(coordinator)
    coordinator.store.clock.advance(5 * 60)  # 08:10: Bob's own move
    await _move(coordinator)
    coordinator.store.clock.advance(30 * 60)  # 08:40
    await coordinator._settle()


def test_a_move_inside_the_notice_delay_shows_the_mail_beside_its_line(bob):
    coordinator, seen = bob
    asyncio.run(_day(coordinator))
    move = next(t for t in seen if t["event"] == "bob_move")
    assert move["at"] == "08:10" and move["mail"] is True, seen


def test_the_mail_is_answered_by_its_own_wake(bob):
    coordinator, seen = bob
    asyncio.run(_day(coordinator))
    wakes = [t for t in seen if t["event"].startswith("delivery:")]
    assert [t["mail"] for t in wakes] == [True], seen
    outcomes = [e.outcome for e in coordinator.store.observations.timeline.read() if e.kind == "wake_outcome"]
    assert "empty_wake_skipped" not in outcomes


def test_a_move_after_the_mail_was_noticed_still_takes_it(bob):
    coordinator, seen = bob

    async def day():
        coordinator.store.clock.advance(5 * 60)
        await _mail_bob(coordinator)
        coordinator.store.clock.advance(40 * 60)  # 08:45: noticed at 08:35; its wake has not run yet
        await _move(coordinator)

    asyncio.run(day())
    move = next(t for t in seen if t["event"] == "bob_move")
    assert move["mail"] is True, seen
