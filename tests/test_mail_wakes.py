"""A mail wakes exactly the coworkers it was really delivered to."""

from __future__ import annotations

import json
import mailbox
from email.message import EmailMessage

import pytest
from envelopes import sent_summary

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator.checkpoints.models import (
    ToolCallCheckpointObservation,
)
from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.deliveries import (
    DeliveriesConfig,
    DeliverySpace,
)
from coworker_bench.environment.coordinator.mail_recipients import resolve_recipients
from coworker_bench.environment.coordinator.runtime import Coordinator

AGENT, BOB, CAROL = "agent@x.com", "bob@x.com", "carol@x.com"


@pytest.fixture
def mail_root(tmp_path, monkeypatch):
    """A mail data root holding one mail the agent sent to Bob and Carol."""
    root = tmp_path / "mail"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    (root / "identities.json").write_text(json.dumps({"target_agent": {"email": AGENT}}))
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = AGENT, f"{BOB}, {CAROL}", "Plan"
    msg["Message-ID"] = "<plan@x.com>"
    msg["Date"] = "Mon, 04 Jan 2027 09:00:00 +0000"
    msg.set_content("Thoughts?")
    box = mailbox.mbox(str(root / "inbox.mbox"))
    box.add(msg)
    box.close()
    return root


def test_a_reply_to_your_own_mail_wakes_every_original_recipient(mail_root):
    """A reply to your own mail must wake every original recipient. The mail app sends it to Bob and Carol, and
    both must be woken, not only Bob (the first To).
    """
    recipients = resolve_recipients(
        "mail_server_reply_mail", {"input": {"original_mail_id": "<plan@x.com>", "body": "Ping"}}, "target_agent"
    )
    assert recipients == [BOB, CAROL]


def test_a_reply_to_a_received_mail_still_wakes_only_its_sender(mail_root):
    (mail_root / "identities.json").write_text(json.dumps({"bob_vca": {"email": BOB}}))
    recipients = resolve_recipients(
        "mail_server_reply_mail", {"input": {"original_mail_id": "<plan@x.com>", "body": "Sure"}}, "bob_vca"
    )
    assert recipients == [AGENT]


@pytest.mark.parametrize("tool", ["mail_server_send_mail", "mail_server_forward_mail"])
def test_bcc_recipients_are_woken(tool, mail_root):
    """Bcc recipients must be woken. A coworker on Bcc gets the mail and must wake, as To and Cc
    recipients do."""
    recipients = resolve_recipients(tool, {"input": {"to_email": BOB, "bcc": [CAROL]}}, "target_agent")
    assert recipients == [BOB, CAROL]


@pytest.mark.parametrize(
    ("tool", "input"),
    [
        ("mail_server_reply_mail", {"original_mail_id": "<plan@x.com>", "body": "Ping"}),
        ("mail_server_reply_all_mail", {"original_mail_id": "<plan@x.com>", "body": "Ping"}),
        ("mail_server_forward_mail", {"original_mail_id": "<plan@x.com>", "to_email": BOB}),
    ],
)
def test_a_reply_or_forward_from_an_unidentified_caller_wakes_no_one(tool, input, mail_root):
    """The mail app refuses it, so nothing is delivered."""
    assert resolve_recipients(tool, {"input": input}, None) is None
    assert resolve_recipients(tool, {"input": input}, "nobody") is None


def _coordinator(tmp_path) -> tuple[Coordinator, CoordinatorConfig]:
    coordinator = Coordinator(root=tmp_path / "coordinator")
    deliveries = DeliveriesConfig(
        spaces=[DeliverySpace(id="bob-inbox", app="mail", kind="mailbox", members=["bob_vca"])],
        emails={"bob_vca": BOB, "target_agent": AGENT},
    )
    # Only membership of `agents` matters to the wake policy, so a stand-in is enough.
    config = CoordinatorConfig.model_construct(enabled=True, agents={"bob_vca": object()}, deliveries=deliveries)
    return coordinator, config


def _send(sequence: int, result_summary: dict) -> ToolCallCheckpointObservation:
    return ToolCallCheckpointObservation(
        sequence=sequence,
        actor_id="target_agent",
        tool_name="mail_server_send_mail",
        arguments={"input": {"to_email": BOB}, "resolved_recipients": [BOB]},
        result_summary=result_summary,
        timestamp="2027-01-04T09:00:00+00:00",
    )


def test_a_stored_mail_wakes_its_recipient(tmp_path):
    coordinator, config = _coordinator(tmp_path)
    coordinator._process_deliveries(config, _send(1, sent_summary("<m1@x.com>", ["bob@x.com"])))
    [wake] = coordinator.store.completions.read().pending
    assert wake.label == "delivery-wake:bob_vca"
