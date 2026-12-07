"""The mail app, for the conformance cases: a small mailbox, and what the app does not do yet."""

from __future__ import annotations

import json
import mailbox
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path

from harness import OWEN, PRIYA, TARGET, ToolSpec

ADDRESS = {TARGET: "agent@example.com", PRIYA: "priya@example.com", OWEN: "owen@example.com"}
HELLO = "<m1@example.com>"  # priya to the agent
FILES = "<m2@example.com>"  # priya to the agent, with a text attachment
PRIVATE = "<m3@example.com>"  # priya to owen: the agent is no party to it
BASE = datetime(2025, 3, 3, 9, 0, tzinfo=UTC)


def _message(n: int, sender: str, to: str, subject: str, body: str, attachment: tuple[str, bytes] | None = None):
    mail = EmailMessage()
    mail["From"], mail["To"], mail["Subject"] = ADDRESS[sender], ADDRESS[to], subject
    mail["Date"] = format_datetime(BASE + timedelta(hours=n))
    mail["Message-ID"] = f"<m{n}@example.com>"
    mail["X-Body-Format"] = "plain"
    mail.set_content(body)
    if attachment:
        mail.add_attachment(attachment[1], maintype="text", subtype="plain", filename=attachment[0])
    stored = mailbox.mboxMessage(mail)
    stored.set_from(
        "MAILER-DAEMON", (BASE + timedelta(hours=n)).timetuple()
    )  # the separator line, on the world's clock
    return stored


class MailAdapter:
    app = "mail"
    soft_delete = False
    stamped = True

    def env(self, root: Path) -> dict[str, str]:
        return {"APP_MAIL_DATA_ROOT": str(root), "ACTOR_FS_TENANCY": str(root.parent / "tenancy.json")}

    def seed(self, root: Path) -> None:
        drive = root.parent / "drive"
        drive.mkdir(exist_ok=True)
        (root.parent / "tenancy.json").write_text(json.dumps({TARGET: [{"prefix": "/", "physical": str(drive)}]}))
        (root / "identities.json").write_text(json.dumps({k: {"email": v} for k, v in ADDRESS.items()}))
        box = mailbox.mbox(str(root / "inbox.mbox"))
        box.add(_message(1, PRIYA, TARGET, "Hello", "Hello there."))
        box.add(_message(2, PRIYA, TARGET, "Files", "See attached.", ("notes.txt", b"alpha\nbeta\n")))
        box.add(_message(3, PRIYA, OWEN, "Private", "Only for owen."))
        box.flush()
        box.close()

    def stored_text(self, root: Path, space: str) -> str:
        return (root / "inbox.mbox").read_text(encoding="utf-8", errors="replace")

    def break_writes(self, monkeypatch) -> None:
        import os

        def failing(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr("utils.mbox_utils.UTF8Mbox.add", failing)
        monkeypatch.setattr(os, "makedirs", failing)
        monkeypatch.setattr("tools.save_attachment.write_saved", failing)

    def reads_as_deleted(self, h, deleted: dict) -> bool:
        return False

    def tools(self) -> list[ToolSpec]:
        return TOOLS


def _send(subject: str = "Plan", body: str = "Let us meet.") -> dict:
    return {"input": {"from_email": ADDRESS[TARGET], "to_email": ADDRESS[PRIYA], "subject": subject, "body": body}}


def _reply(s: str) -> dict:
    return {"input": {"original_mail_id": HELLO, "body": "Thanks."}}


# What each tool does not do yet, by case.
HOST_CLOCK = "the mbox separator line of a new mail carries the host's clock; the store stamps it from the world's clock when the apps keep their data in a store"
WRITE_GAPS = {"C14d": HOST_CLOCK}

TOOLS = [
    ToolSpec("list_mails", "list", valid=lambda s: {}, all_optional=True),
    ToolSpec("read_mail", "read", valid=lambda s: {"mail_id": HELLO}, id_field="mail_id"),
    ToolSpec("search_mail", "list", valid=lambda s: {"input": {"subject": "Hello"}}),
    ToolSpec("send_mail", "create", valid=lambda s: _send(), text_fields=["input.body"], known_gaps=WRITE_GAPS),
    ToolSpec(
        "reply_mail",
        "create",
        valid=_reply,
        id_field="input.original_mail_id",
        text_fields=["input.body"],
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "reply_all_mail",
        "create",
        valid=_reply,
        id_field="input.original_mail_id",
        text_fields=["input.body"],
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "forward_mail",
        "create",
        valid=lambda s: {"input": {"original_mail_id": HELLO, "to_email": ADDRESS[OWEN], "body": "FYI"}},
        id_field="input.original_mail_id",
        text_fields=["input.body"],
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec("open_attachment", "read", valid=lambda s: {"mail_id": FILES, "name": "notes.txt"}, id_field="mail_id"),
    ToolSpec(
        "save_attachment",
        "act",
        valid=lambda s: {"mail_id": FILES, "name": "notes.txt", "dest_path": "/saved.txt"},
        id_field="mail_id",
        nonblank_fields=["name", "dest_path"],
    ),
]

ADAPTER = MailAdapter()
