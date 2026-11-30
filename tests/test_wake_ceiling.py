"""The reactive-wake ceiling counts per coworker, and the grader warns when a coworker hits it."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from envelopes import sent_summary

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import DeliveriesConfig, DeliverySpace
from coworker_bench.grader.health import wake_ceiling_warnings

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"
EMAILS = {"bob_vca": "bob@x.com", "carol_vca": "carol@x.com"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Two coworkers, Bob and Carol, each allowed one reactive wake."""
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    deliveries = DeliveriesConfig(
        spaces=[DeliverySpace(id=f"{a}-inbox", app="mail", kind="mailbox", members=[a]) for a in EMAILS],
        emails=EMAILS,
        max_reactive_wakes=1,
    )
    config = CoordinatorConfig.model_construct(
        enabled=True,
        agents={a: SimpleNamespace(actor_id=a) for a in EMAILS},
        deliveries=deliveries,
        checkpoints=[],
        events=[],
    )
    monkeypatch.setattr(coordinator.store.config, "read", lambda: config)
    coordinator.store.clock.configure("virtual", START, END)
    return coordinator, config


def _mail(world, actor_id: str) -> None:
    coordinator, config = world
    address = EMAILS[actor_id]
    observation = coordinator.store.observations.tool_calls.record(
        actor_id="target_agent",
        tool_name="mail_server_send_mail",
        arguments={"input": {"to_email": address, "subject": "Q", "body": "please"}, "resolved_recipients": [address]},
        result_summary=sent_summary("<m@x.com>", [address]),
        error=None,
    )
    coordinator._process_deliveries(config, observation)


def _woken(world) -> list[str]:
    return [r.recipient_actor_id for r in world[0].store.observations.deliveries.read() if r.scheduled]


def test_one_coworker_at_its_ceiling_does_not_silence_another(world):
    """One coworker reaching its ceiling must not silence another. Bob's one wake must not use up the run's
    ceiling, so Carol is still woken.
    """
    _mail(world, "bob_vca")
    _mail(world, "carol_vca")
    assert _woken(world) == ["bob_vca", "carol_vca"]


def test_the_grader_warns_when_a_coworker_hits_its_ceiling(world):
    coordinator, _ = world
    _mail(world, "bob_vca")
    coordinator.store.completions.pop_due(coordinator.store.clock.now() + runtime.timedelta(hours=1))
    _mail(world, "bob_vca")  # Bob's first wake has run, so this one would need a new wake
    assert _woken(world) == ["bob_vca"]
    run = SimpleNamespace(
        timeline=lambda: [e.model_dump(mode="json") for e in coordinator.store.observations.timeline.read()]
    )
    assert wake_ceiling_warnings(run) == [
        "coworker bob_vca hit its wake ceiling: 1 message(s) from the agent woke nobody"
    ]
