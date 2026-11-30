"""A reply to your own mail is stamped with everyone the mail app sends it to."""

from __future__ import annotations

import json
import mailbox
from email.message import EmailMessage

import pytest

from coworker_bench.environment.coordinator import mail_recipients

ME, ALICE, BOB = "me@corp.com", "alice@corp.com", "bob@corp.com"


@pytest.fixture
def sent(tmp_path, monkeypatch):
    """Seed one mail the agent sent; returns a function that sets its To header."""
    root = tmp_path / "mail"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    (root / "identities.json").write_text(json.dumps({"target_agent": {"email": ME}}))

    def seed(to: str) -> None:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = ME, to, "plan"
        msg["Message-ID"] = "<m1@corp.com>"
        msg["Date"] = "Mon, 06 Jan 2025 09:00:00 +0000"
        msg.set_content("hello")
        box = mailbox.mbox(str(root / "inbox.mbox"))
        box.add(msg)
        box.close()

    return seed


def _reply() -> list[str] | None:
    return mail_recipients.resolve_recipients(
        "mail_server_reply_mail", {"input": {"original_mail_id": "<m1@corp.com>", "body": "x"}}, "target_agent"
    )


def test_every_original_recipient_is_stamped(sent):
    sent(f"{ALICE}, {BOB}")
    assert _reply() == [ALICE, BOB]


def test_the_sender_is_left_out_when_they_were_also_a_recipient(sent):
    """The sender must be left out of the stamps when they were also a recipient. Every other recipient must be
    stamped and woken.
    """
    sent(f"{ME}, {ALICE}")
    assert _reply() == [ALICE]


def test_a_mail_sent_only_to_yourself_is_answered_to_yourself(sent):
    sent(ME)
    assert _reply() == [ME]
