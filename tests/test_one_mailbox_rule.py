"""One rule for which `.mbox` is the world's mailbox, read the same by the mail app, the coordinator, the
compiler and the grader (`world_contract.mailfmt.mailbox_name`).
"""

from __future__ import annotations

import mailbox
from email.message import EmailMessage
from pathlib import Path

import pytest

from coworker_bench.check.manifest import _mailbox_errors
from coworker_bench.compiler.mail_seed import seed_mail
from coworker_bench.environment.apps._shared.world_contract.world_contract.mailfmt import (
    mailbox_name,
    mailbox_path,
)
from coworker_bench.environment.coordinator import mail_recipients
from coworker_bench.grader.run import mailbox_bytes


@pytest.mark.parametrize(
    "names, expected",
    [
        (["archive.mbox", "inbox.mbox", "zeta.mbox"], "inbox.mbox"),
        (["b.mbox", "a.mbox", "notes.txt"], "a.mbox"),
        (["identities.json"], None),
        ([], None),
    ],
)
def test_the_rule(names, expected):
    assert mailbox_name(names) == expected


def _seed(path: Path, subject: str) -> None:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "a@x.com", "b@x.com", subject
    m["Message-ID"], m["Date"] = f"<{subject}@x.com>", "Mon, 06 Jan 2025 09:00:00 +0000"
    m.set_content("x")
    box = mailbox.mbox(str(path))
    box.add(m)
    box.flush()
    box.close()


@pytest.fixture
def task(tmp_path):
    mail = tmp_path / "seed_appsdata" / "mail"
    mail.mkdir(parents=True)
    _seed(mail / "inbox.mbox", "in-inbox")
    _seed(mail / "archive.mbox", "in-archive")
    return tmp_path


def test_the_compiler_reads_the_mailbox_the_app_reads(task):
    mail = task / "seed_appsdata" / "mail"
    assert [str(m["Subject"]) for _, m in seed_mail(task)] == ["in-inbox"]
    assert mailbox_path(mail) == str(mail / "inbox.mbox")


def test_the_check_refuses_a_second_mailbox(task):
    [error] = _mailbox_errors(task)
    assert "seed_appsdata/mail/archive.mbox" in error and "seed_appsdata/mail/inbox.mbox" in error
    (task / "seed_appsdata" / "mail" / "archive.mbox").unlink()
    assert _mailbox_errors(task) == []


def test_the_coordinator_reads_the_mailbox_the_app_reads(task, monkeypatch):
    mail = task / "seed_appsdata" / "mail"
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(mail))
    assert mail_recipients._mbox_path() == str(mail / "inbox.mbox")
    (mail / "inbox.mbox").unlink()
    assert mail_recipients._mbox_path() == str(mail / "archive.mbox")
    (mail / "archive.mbox").unlink()
    assert mail_recipients._mbox_path() == str(mail / "sent.mbox")


def test_the_grader_reads_the_mailbox_the_app_reads():
    members = {
        ".apps_data/mail/archive.mbox": b"archive",
        ".apps_data/mail/inbox.mbox": b"inbox",
        ".apps_data/mail/old/0.mbox": b"deep",
    }
    assert mailbox_bytes(members) == b"inbox"
    del members[".apps_data/mail/inbox.mbox"]
    assert mailbox_bytes(members) == b"archive"
