"""Whom a mail to a distribution list wakes, on the probe task's list."""

from __future__ import annotations

import json
import mailbox
from email.message import EmailMessage
from pathlib import Path

import pytest
from envelopes import sent_summary

pytest.importorskip("fastmcp")

from coworker_bench.compiler.coordinator import build_coordinator_state
from coworker_bench.compiler.mail_directory import write_mail_directory
from coworker_bench.environment.coordinator.checkpoints.models import (
    ToolCallCheckpointObservation,
)
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.mail_recipients import resolve_recipients
from coworker_bench.environment.coordinator.runtime import Coordinator
from coworker_bench.task.loader import load_manifest

PROBE = Path(__file__).resolve().parent / "fixtures" / "probe" / "task.manifest.json"

ANALYST = "analyst@probeworks.example"
MIRA = "mira.okafor@probeworks.example"
UMA = "uma.reyes@probeworks.example"
LIST = "probe-list@probeworks.example"


@pytest.fixture(scope="module")
def build(tmp_path_factory) -> Path:
    """The probe's compiled mail directory, identities and coordinator config."""
    out = tmp_path_factory.mktemp("build")
    task = load_manifest(PROBE)
    write_mail_directory(task, out)
    build_coordinator_state(task, out)
    return out


@pytest.fixture
def mail_root(build, tmp_path, monkeypatch) -> Path:
    root = tmp_path / "mail"
    root.mkdir()
    for name in ("directory.json", "identities.json"):
        (root / name).write_bytes((build / "seed_appsdata" / "mail" / name).read_bytes())
    (root / "inbox.mbox").touch()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    return root


def _store(root: Path, mail_id: str, sender: str, to: str) -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, "Q3 numbers"
    msg["Message-ID"], msg["Date"] = mail_id, "Tue, 05 Jan 2027 09:00:00 +0000"
    msg.set_content("Please check the Q3 numbers.")
    box = mailbox.mbox(str(root / "inbox.mbox"))
    box.add(msg)
    box.close()


class World:
    """The compiled coordinator, fed mail calls as the gateway records them."""

    def __init__(self, build: Path, root: Path, *, muted: bool = True) -> None:
        data = json.loads((build / "coordinator_state" / "config" / "config.json").read_text())
        if not muted:  # as if Mira had not muted the list
            for space in data["deliveries"]["spaces"]:
                space.pop("no_wake", None)
        self.config = CoordinatorConfig.model_validate(data)
        self.coordinator = Coordinator(root=root)
        self.sequence = 0

    def call(self, tool: str, actor: str = "target_agent", **input) -> list[str] | None:
        """One mail call by `actor` that the app stored; returns its stamped delivery set."""
        self.sequence += 1
        arguments = {"input": input}
        stamp = resolve_recipients(f"mail_server_{tool}", arguments, actor)
        self.coordinator._process_deliveries(
            self.config,
            ToolCallCheckpointObservation(
                sequence=self.sequence,
                actor_id=actor,
                tool_name=f"mail_server_{tool}",
                arguments={**arguments, "resolved_recipients": stamp},
                result_summary=sent_summary(f"<m{self.sequence}@probeworks.example>", stamp or []),
                timestamp="2027-01-05T09:00:00+00:00",
            ),
        )
        return stamp

    def woken(self) -> list[str]:
        """The coworker of each pending reactive wake, once per wake."""
        return sorted(
            c.label.removeprefix("delivery-wake:")
            for c in self.coordinator.store.completions.read().pending
            if c.label.startswith("delivery-wake:")
        )

    def delivered(self) -> list[str]:
        """The recipient of each delivery record, once per record."""
        return sorted(r.recipient_actor_id for r in self.coordinator.store.observations.deliveries.read())


def test_a_mail_to_the_list_wakes_each_member_once_but_not_the_sender(build, mail_root, tmp_path):
    world = World(build, tmp_path / "coordinator", muted=False)
    assert world.call("send_mail", from_email=ANALYST, to_email=LIST, subject="Q3", body="hi") == [LIST]
    assert world.delivered() == ["mira_vca", "uma_vca"]
    assert world.woken() == ["mira_vca", "uma_vca"]


def test_a_member_who_muted_the_list_gets_its_mail_without_a_wake(build, mail_root, tmp_path):
    world = World(build, tmp_path / "coordinator")
    world.call("send_mail", from_email=ANALYST, to_email=LIST, subject="Q3", body="hi")
    assert world.delivered() == ["mira_vca", "uma_vca"]
    assert world.woken() == ["uma_vca"]


@pytest.mark.parametrize("to", [[LIST, MIRA], [MIRA, LIST]])
def test_a_member_mailed_directly_and_through_a_muted_list_is_woken(build, mail_root, tmp_path, to):
    """Mira muted the list, not her own mailbox. A mail to her own address wakes her, whichever of the two
    addresses comes first, and she still has one delivery and one wake.
    """
    world = World(build, tmp_path / "coordinator")
    world.call("send_mail", from_email=ANALYST, to_email=to, subject="Q3", body="hi")
    assert world.delivered() == ["mira_vca", "uma_vca"]
    assert world.woken() == ["mira_vca", "uma_vca"]


def test_a_member_mailed_directly_and_through_the_list_is_woken_once(build, mail_root, tmp_path):
    world = World(build, tmp_path / "coordinator", muted=False)
    world.call("send_mail", from_email=ANALYST, to_email=[LIST, UMA], cc=[MIRA], subject="Q3", body="hi")
    assert world.delivered() == ["mira_vca", "uma_vca"]
    assert world.woken() == ["mira_vca", "uma_vca"]


def test_the_agent_replying_to_all_on_a_list_mail_wakes_its_sender_and_the_list(build, mail_root, tmp_path):
    """Mira wrote to the list. The agent's reply-all goes to Mira and the list (sender, To and Cc, minus the
    caller), so Mira and Uma are each woken once.
    """
    _store(mail_root, "<ask@probeworks.example>", MIRA, LIST)
    world = World(build, tmp_path / "coordinator")
    assert world.call("reply_all_mail", original_mail_id="<ask@probeworks.example>", body="on it") == [MIRA, LIST]
    assert world.woken() == ["mira_vca", "uma_vca"]


def test_the_agent_replying_to_a_list_mail_wakes_its_sender_only(build, mail_root, tmp_path):
    _store(mail_root, "<ask@probeworks.example>", UMA, LIST)
    world = World(build, tmp_path / "coordinator", muted=False)
    assert world.call("reply_mail", original_mail_id="<ask@probeworks.example>", body="on it") == [UMA]
    assert world.woken() == ["uma_vca"]


def test_the_agent_replying_to_its_own_list_mail_wakes_the_list_again(build, mail_root, tmp_path):
    _store(mail_root, "<mine@probeworks.example>", ANALYST, LIST)
    world = World(build, tmp_path / "coordinator", muted=False)
    assert world.call("reply_mail", thread_id="<mine@probeworks.example>", body="one more") == [LIST]
    assert world.woken() == ["mira_vca", "uma_vca"]


def test_a_coworker_replying_to_all_on_a_list_mail_wakes_no_one(build, mail_root, tmp_path):
    """Uma answers the agent's list mail to all: it is delivered to the agent and Mira, and, as for any
    coworker's mail, wakes no other coworker.
    """
    _store(mail_root, "<mine@probeworks.example>", ANALYST, LIST)
    world = World(build, tmp_path / "coordinator", muted=False)
    assert world.call("reply_all_mail", actor="uma_vca", original_mail_id="<mine@probeworks.example>", body="ok") == [
        ANALYST,
        LIST,
    ]
    assert world.delivered() == ["mira_vca", "target_agent"]
    assert world.woken() == []
