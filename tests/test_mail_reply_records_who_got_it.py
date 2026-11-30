"""A reply by `thread_id` is recorded, and wakes, as going to whoever the mail app really sent it to."""

from __future__ import annotations

import asyncio
import json
import mailbox
from email.message import EmailMessage

import pytest
from envelopes import result, sent_envelope

pytest.importorskip("fastmcp")

from fastmcp import Client, FastMCP

from coworker_bench.environment.coordinator.agents.models import (
    AgentConfig,
    VCAHarnessConfigEnriched,
    VirtualCoworkerAgent,
)
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import DeliveriesConfig, DeliverySpace
from coworker_bench.environment.coordinator.mail_recipients import delivered_recipients
from coworker_bench.environment.coordinator.middleware import CoordinatorToolCallMiddleware
from coworker_bench.environment.coordinator.runtime import Coordinator, set_coordinator_for_tests

ME, PRIYA, OWEN = "me@corp.test", "priya@corp.test", "owen@corp.test"
THREAD = "<m1@corp.test>"


def _coworker(actor_id: str) -> VirtualCoworkerAgent:
    harness = VCAHarnessConfigEnriched(
        agent_config=AgentConfig(agent_config_id="loop_agent", agent_name="loop", agent_config_values={}),
        orchestrator_model="stand-in",
    )
    return VirtualCoworkerAgent(
        actor_id=actor_id, system_prompt="{persona}", persona=actor_id, instructions="", vca_harness_config=harness
    )


def _add(box_path, message_id: str, sender: str, to: str, date: str, thread: str | None = None) -> None:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Date"], m["Message-ID"] = sender, to, "Plan", date, message_id
    if thread:
        m["X-Thread-ID"] = thread
    m.set_content("x")
    box = mailbox.mbox(str(box_path))
    box.add(mailbox.mboxMessage(m))
    box.flush()
    box.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Priya wrote to me and Owen; Priya and Owen each have a mailbox and would be woken."""
    root = tmp_path / "mail"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    (root / "identities.json").write_text(
        json.dumps({"target_agent": {"email": ME}, "priya_vca": {"email": PRIYA}, "owen_vca": {"email": OWEN}})
    )
    _add(root / "inbox.mbox", THREAD, PRIYA, f"{ME}, {OWEN}", "Mon, 03 Mar 2031 09:01:00 +0000")
    coordinator = Coordinator(root=tmp_path / "coordinator")
    coordinator.store.config.write(
        CoordinatorConfig(
            enabled=True,
            agents={"priya_vca": _coworker("priya_vca"), "owen_vca": _coworker("owen_vca")},
            deliveries=DeliveriesConfig(
                spaces=[
                    DeliverySpace(id="mb_priya", app="mail", kind="mailbox", members=["priya_vca"], address=PRIYA),
                    DeliverySpace(id="mb_owen", app="mail", kind="mailbox", members=["owen_vca"], address=OWEN),
                ],
                emails={"target_agent": ME, "priya_vca": PRIYA, "owen_vca": OWEN},
                wake_delay_seconds=86_400,  # far off, so the wake stays pending where the test can see it
            ),
        )
    )
    coordinator._started = True
    set_coordinator_for_tests(coordinator)
    yield root
    set_coordinator_for_tests(None)


def _reply_by_thread(root, answered_to: list[str]) -> None:
    """The agent replies by thread. While the call is on its way, Owen answers everyone in the thread,
    so the app answers Owen's mail and sends to him."""
    app = FastMCP("mail")

    @app.tool
    def mail_server_reply_mail(input: dict, caller_actor_id: str | None = None):
        _add(
            root / "inbox.mbox",
            "<m2@corp.test>",
            OWEN,
            f"{PRIYA}, {ME}",
            "Mon, 03 Mar 2031 09:05:00 +0000",
            thread=THREAD,
        )
        return result(sent_envelope("<r1@corp.test>", answered_to))

    app.add_middleware(CoordinatorToolCallMiddleware())

    async def call() -> None:
        async with Client(app) as client:
            await client.call_tool(
                "mail_server_reply_mail", {"input": {"thread_id": THREAD, "body": "Agreed."}}, raise_on_error=False
            )

    asyncio.run(call())


def test_the_record_and_the_wake_follow_the_apps_answer(world):
    from coworker_bench.environment.coordinator.runtime import get_coordinator

    _reply_by_thread(world, [OWEN])
    store = get_coordinator().store
    [call] = store.observations.tool_calls.read()
    assert call.arguments["resolved_recipients"] == [OWEN]
    assert [d.recipient_actor_id for d in store.observations.deliveries.read()] == ["owen_vca"]


def test_with_no_race_the_record_is_unchanged(world):
    from coworker_bench.environment.coordinator.runtime import get_coordinator

    _reply_by_thread(world, [PRIYA])
    [call] = get_coordinator().store.observations.tool_calls.read()
    assert call.arguments["resolved_recipients"] == [PRIYA]


@pytest.mark.parametrize(
    "content, expected",
    [
        (sent_envelope("<a@x>", ["Owen@Corp.test", "owen@corp.test", "Priya <priya@corp.test>"]), [OWEN, PRIYA]),
        (sent_envelope("<a@x>", []), None),
        ({"ok": True, "data": {"id": "<a@x>"}}, None),
        (None, None),
        ("text", None),
    ],
)
def test_delivered_recipients_reads_the_answer(content, expected):
    assert delivered_recipients(content) == expected
