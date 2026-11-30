"""A coworker's wake item for a mail is built from the stored mail, not from the call's arguments."""

import json
from email.message import EmailMessage

import pytest

from coworker_bench.environment.coordinator.deliveries import (
    DeliveriesConfig,
    DeliveryRecord,
    DeliverySpace,
    _render_directed,
    compile_verb,
    wake_context_items,
)

CFG = DeliveriesConfig(
    spaces=[
        DeliverySpace(id="priya-inbox", app="mail", kind="mailbox", members=["priya_vca"], address="priya@corp.test")
    ],
    emails={"target_agent": "robin@corp.test", "priya_vca": "priya@corp.test", "owen_vca": "owen@corp.test"},
    names={"target_agent": "Robin Ashby", "priya_vca": "Priya N", "owen_vca": "Owen C"},
)
REC = DeliveryRecord(
    app="mail",
    space_id="priya-inbox",
    sender_actor_id="target_agent",
    recipient_actor_id="priya_vca",
    via="recipient",
    source_call_sequence=7,
    timestamp="t",
    sim_time="t",
)


def _call(tool, inp, mail_id):
    return {
        "sequence": 7,
        "actor_id": "target_agent",
        "tool_name": tool,
        "error": None,
        "arguments": {"input": inp, "resolved_recipients": ["priya@corp.test"]},
        "result_summary": {
            "text": json.dumps({"id": mail_id, "changed": True, "recipients": ["priya@corp.test"], "undelivered": []}),
            "outcome": {"ok": True, "code": None, "id": mail_id, "changed": True, "act_failed": False},
        },
    }


FORWARD = _call(
    "mail_server_forward_mail",
    {"original_mail_id": "<proof@copperleaf.example>", "to_email": "priya@corp.test"},
    "<fw1@corp.test>",
)
REPLY = _call(
    "mail_server_reply_mail", {"original_mail_id": "<q@corp.test>", "body": "Thursday works."}, "<re1@corp.test>"
)


@pytest.fixture(autouse=True)
def mailbox_with_the_sent_mail(tmp_path, monkeypatch):
    root = tmp_path / "mail"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    fwd = EmailMessage()
    fwd["From"], fwd["To"], fwd["Subject"] = "robin@corp.test", "priya@corp.test", "Fwd: Proof approved"
    fwd["Message-ID"], fwd["Date"] = "<fw1@corp.test>", "Mon, 06 Jan 2025 09:00:00 +0000"
    fwd.set_content(
        "---------- Forwarded message ---------\nFrom: dana@copperleaf.example\n\nApproved, print Thursday."
    )
    fwd.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="proof.pdf")
    reply = EmailMessage()
    reply["From"], reply["To"], reply["Subject"] = "robin@corp.test", "priya@corp.test", "Re: Thursday slot"
    reply["Message-ID"], reply["Date"] = "<re1@corp.test>", "Mon, 06 Jan 2025 10:00:00 +0000"
    reply.set_content("Thursday works.")
    (root / "inbox.mbox").write_bytes(
        b"".join(b"From MAILER-DAEMON Mon Jan  6 09:00:00 2025\n" + m.as_bytes() + b"\n\n" for m in (fwd, reply))
    )


def test_a_forward_shows_its_subject_text_and_attachments():
    out = _render_directed(CFG, REC, FORWARD)
    assert 'subject: "Fwd: Proof approved"' in out
    assert "Approved, print Thursday." in out and "proof.pdf" in out


def test_a_reply_shows_its_subject():
    out = _render_directed(CFG, REC, REPLY)
    assert 'subject: "Re: Thursday slot"' in out and "| Thursday works." in out


def test_a_coworker_can_pass_on_an_attachment_she_got_by_forward():
    items = wake_context_items([REC], {7: FORWARD})
    assert items[0]["attachments"] == ["proof.pdf"]
    call = compile_verb(
        CFG, "priya_vca", items, "write", {"person": "owen_vca", "words": "Here is the proof.", "attach": "proof.pdf"}
    )
    assert call["tool"] == "mail_server_forward_mail"


def test_without_a_readable_mailbox_the_arguments_are_used(monkeypatch, tmp_path):
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(tmp_path / "nowhere"))
    send = _call(
        "mail_server_send_mail",
        {
            "from_email": "robin@corp.test",
            "to_email": "priya@corp.test",
            "subject": "Proof",
            "body": "see attached",
            "attachments": ["/press/proof.pdf"],
        },
        "<s1@corp.test>",
    )
    out = _render_directed(CFG, REC, send)
    assert 'subject: "Proof"' in out and "proof.pdf" in out and "| see attached" in out


def test_a_seed_with_an_accented_from_line_does_not_hide_the_forward(tmp_path, monkeypatch):
    """Plain `mailbox.mbox` decodes each `From ` separator line as ASCII, so one seeded mail from amélie@...
    made the whole lookup fail and the forward's item fall back to its empty arguments.
    """
    root = tmp_path / "accented"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    seed = (
        "From amélie.petrov@corp.test Mon Jan  6 08:00:00 2025\nFrom: amelie.petrov@corp.test\n"
        "To: robin@corp.test\nSubject: Budget\nMessage-ID: <b1@corp.test>\n\nPlease check.\n\n"
    )
    fwd = EmailMessage()
    fwd["From"], fwd["To"], fwd["Subject"] = "robin@corp.test", "priya@corp.test", "Fwd: Proof approved"
    fwd["Message-ID"] = "<fw1@corp.test>"
    fwd.set_content("Approved, print Thursday.")
    (root / "inbox.mbox").write_bytes(
        seed.encode() + b"From MAILER-DAEMON Mon Jan  6 09:00:00 2025\n" + fwd.as_bytes() + b"\n\n"
    )
    out = _render_directed(CFG, REC, FORWARD)
    assert 'subject: "Fwd: Proof approved"' in out and "Approved, print Thursday." in out
