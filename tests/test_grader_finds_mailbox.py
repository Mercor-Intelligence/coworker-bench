"""The grader finds the mailbox the way the mail app does: the first `*.mbox` in the mail folder."""

import json
from email.message import EmailMessage

import pytest

from coworker_bench.grader.run import Run, mailbox_bytes
from coworker_bench.task.run_bundle import CALLS_PATH


def _files(mbox_path):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "robin@corp.test", "priya@corp.test", "Fwd: Proof approved"
    m["Message-ID"], m["Date"] = "<fw1@corp.test>", "Mon, 06 Jan 2025 09:00:00 +0000"
    m.set_content("FYI\n---------- Forwarded message ---------\nApproved, print Thursday.")
    raw = b"From MAILER-DAEMON Mon Jan  6 09:00:00 2025\n" + m.as_bytes() + b"\n"
    call = {
        "sequence": 3,
        "actor_id": "target_agent",
        "tool_name": "mail_server_forward_mail",
        "error": None,
        "sim_time": "2025-01-06T09:00:00+00:00",
        "arguments": {
            "input": {"original_mail_id": "<a@x>", "to_email": "priya@corp.test", "body": "FYI"},
            "resolved_recipients": ["priya@corp.test"],
        },
        "result_summary": {"text": "Mail sent successfully! Mail ID: <fw1@corp.test>, Recipients: 1 (priya@corp.test)"},
    }
    return {CALLS_PATH: (json.dumps(call) + "\n").encode(), mbox_path: raw}


@pytest.mark.parametrize(
    "path",
    [
        ".apps_data/mail/inbox.mbox",
        ".apps_data/mail/sent.mbox",
        ".apps_data/mail/desk.mbox",
        ".apps_data/mail/seed/desk.mbox",
    ],
)
def test_the_stored_copy_is_found(path):
    [m] = Run(_files(path)).messages()
    assert m.mail_id == "<fw1@corp.test>" and "print Thursday" in m.stored_text


def test_the_top_folder_and_the_first_name_win():
    members = {
        ".apps_data/mail/seed/a.mbox": b"deep",
        ".apps_data/mail/b.mbox": b"top-b",
        ".apps_data/mail/a.mbox": b"top-a",
    }
    assert mailbox_bytes(members) == b"top-a"


def test_a_file_outside_the_mail_folder_is_not_the_mailbox():
    assert mailbox_bytes({"filesystem/notes/old.mbox": b"x"}) is None


def test_a_mailbox_on_the_shared_drive_is_not_the_mailbox():
    assert mailbox_bytes({"filesystem/mail/inbox.mbox": b"written by the agent"}) is None
    assert Run(_files("filesystem/mail/inbox.mbox")).messages()[0].stored_text in ("", None)
