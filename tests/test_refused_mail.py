"""A mail the mail app refused reached no one: no delivery, no wake, no trigger."""

from __future__ import annotations

import asyncio

import pytest
from envelopes import refused_envelope, result, sent_envelope

pytest.importorskip("fastmcp")

from fastmcp import Client, FastMCP

from coworker_bench.environment.coordinator.agents.models import (
    AgentConfig,
    VCAHarnessConfigEnriched,
    VirtualCoworkerAgent,
)
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import (
    DeliveriesConfig,
    DeliverySpace,
)
from coworker_bench.environment.coordinator.events.models import (
    EventDefinition,
    ToolCallCountEventTrigger,
)
from coworker_bench.environment.coordinator.middleware import (
    CoordinatorToolCallMiddleware,
)
from coworker_bench.environment.coordinator.runtime import (
    Coordinator,
    set_coordinator_for_tests,
)

MIRA = "mira@corp.test"
SENT = sent_envelope("<m1@corp.test>", [MIRA])
# A mail app answered a refusal as text in an archived run; the world reads such an answer by its words.
REFUSALS = [
    "Error: subject: Subject cannot be empty",
    "Error: attachment not found: /missing.pdf",
    f"Error: Mail NOT delivered to anyone. NOT delivered to {MIRA}: no such address.",
    "Mailbox is currently busy. Please try again in a moment.",
]


def _mira() -> VirtualCoworkerAgent:
    harness = VCAHarnessConfigEnriched(
        agent_config=AgentConfig(agent_config_id="loop_agent", agent_name="loop", agent_config_values={}),
        orchestrator_model="stand-in",
    )
    return VirtualCoworkerAgent(
        actor_id="mira_vca", system_prompt="{persona}", persona="Mira", instructions="", vca_harness_config=harness
    )


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A coordinator where Mira has a mailbox, and an event that fires on any mail to her."""
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(tmp_path / "mail"))
    coordinator = Coordinator(root=tmp_path / "coordinator")
    coordinator.store.config.write(
        CoordinatorConfig(
            enabled=True,
            agents={"mira_vca": _mira()},
            deliveries=DeliveriesConfig(
                spaces=[DeliverySpace(id="mb_mira", app="mail", kind="mailbox", members=["mira_vca"], address=MIRA)],
                emails={"target_agent": "me@corp.test", "mira_vca": MIRA},
                # far off, so the wake stays pending where the test can see it
                wake_delay_seconds=86_400,
            ),
            events=[
                EventDefinition(
                    event_id="mail_to_mira",
                    trigger=ToolCallCountEventTrigger.model_validate(
                        {
                            "count": 1,
                            "selector": {
                                "tool_name": "mail_server_send_mail",
                                "argument_conditions": [
                                    {"path": ["resolved_recipients"], "operator": "contains", "value": MIRA},
                                ],
                            },
                        }
                    ),
                )
            ],
        )
    )
    coordinator._started = True  # start() would also check the live gateway URL
    set_coordinator_for_tests(coordinator)
    yield coordinator
    set_coordinator_for_tests(None)


def _send(answer: str) -> None:
    """Send a mail to Mira through the gateway; the stand-in mail app answers `answer`."""
    app = FastMCP("mail")

    @app.tool
    def mail_server_send_mail(input: dict, caller_actor_id: str | None = None):
        return result(answer) if isinstance(answer, dict) else answer

    app.add_middleware(CoordinatorToolCallMiddleware())

    async def call() -> None:
        async with Client(app) as client:
            await client.call_tool(
                "mail_server_send_mail",
                {"input": {"to_email": MIRA, "subject": "Q3", "body": "x"}},
                raise_on_error=False,
            )

    asyncio.run(call())


@pytest.mark.parametrize("answer", REFUSALS)
def test_a_refused_send_delivers_nothing_and_fires_no_trigger(world, answer):
    """A refused send must be recorded with its error and no recipient. Mira must get no delivery or
    wake for a mail that does not exist, and no event may fire on it."""
    _send(answer)
    [call] = world.store.observations.tool_calls.read()
    assert call.error == answer
    assert "resolved_recipients" not in call.arguments
    assert world.store.observations.deliveries.read() == []
    assert world.store.completions.read().pending == []
    assert world.store.event_occurrences.read("mail_to_mira") is None


def test_a_send_the_envelope_refuses_delivers_nothing_and_fires_no_trigger(world):
    _send(refused_envelope("invalid_input", "subject: cannot be empty"))
    [call] = world.store.observations.tool_calls.read()
    assert call.error == "Error (invalid_input): subject: cannot be empty"
    assert "resolved_recipients" not in call.arguments
    assert world.store.observations.deliveries.read() == []
    assert world.store.event_occurrences.read("mail_to_mira") is None


def test_a_sent_mail_still_delivers_and_fires(world):
    """Unchanged: a mail the app stored reaches Mira, wakes her and fires the event."""
    _send(SENT)
    [call] = world.store.observations.tool_calls.read()
    assert call.error is None
    assert call.arguments["resolved_recipients"] == [MIRA]
    [delivery] = world.store.observations.deliveries.read()
    assert delivery.recipient_actor_id == "mira_vca"
    [wake] = world.store.completions.read().pending
    assert wake.label == "delivery-wake:mira_vca"
    assert world.store.event_occurrences.read("mail_to_mira") is not None
