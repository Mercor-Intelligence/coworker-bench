"""The coordinator stamps a reply by `thread_id` with the newest mail in the thread that the caller may read,
as the mail app answers it.
"""

import json

from coworker_bench.environment.coordinator.mail_recipients import resolve_recipients

ROBIN, PRIYA, OWEN = "robin@corp.test", "priya@corp.test", "owen@corp.test"
TEAM = "team@corp.test"


def _mail(mid, frm, to, date):
    return (
        f"From MAILER-DAEMON Mon Jan  6 09:00:00 2025\nFrom: {frm}\nTo: {to}\nSubject: Plan\n"
        f"Message-ID: {mid}\nX-Thread-ID: <t@corp.test>\nDate: {date}\n\nhi\n\n"
    )


def _reply_by_thread(tmp_path, monkeypatch, *mails, lists=None):
    root = tmp_path / "mail"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    (root / "identities.json").write_text(json.dumps({"target_agent": {"email": ROBIN}}))
    (root / "directory.json").write_text(
        json.dumps({"addresses": [ROBIN, PRIYA, OWEN, TEAM], **({"lists": lists} if lists else {})})
    )
    (root / "inbox.mbox").write_text("".join(mails))
    return resolve_recipients(
        "mail_server_reply_mail", {"input": {"thread_id": "<t@corp.test>", "body": "sounds good"}}, "target_agent"
    )


def test_a_hidden_newer_mail_is_skipped(tmp_path, monkeypatch):
    assert _reply_by_thread(
        tmp_path,
        monkeypatch,
        _mail("<t@corp.test>", PRIYA, f"{ROBIN}, {OWEN}", "Mon, 06 Jan 2025 09:00:00 +0000"),
        _mail("<p@corp.test>", OWEN, PRIYA, "Mon, 06 Jan 2025 10:00:00 +0000"),
    ) == [PRIYA]


def test_mail_to_a_list_the_caller_is_on_is_not_hidden(tmp_path, monkeypatch):
    assert _reply_by_thread(
        tmp_path,
        monkeypatch,
        _mail("<t@corp.test>", PRIYA, ROBIN, "Mon, 06 Jan 2025 09:00:00 +0000"),
        _mail("<l@corp.test>", OWEN, TEAM, "Mon, 06 Jan 2025 10:00:00 +0000"),
        lists={TEAM: [ROBIN, PRIYA]},
    ) == [OWEN]


def test_a_mail_with_a_raw_utf8_name_is_not_hidden(tmp_path, monkeypatch):
    """The visibility check must read To/From so that a raw UTF-8 display name still counts."""
    root = tmp_path / "mail"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    (root / "identities.json").write_text(json.dumps({"target_agent": {"email": ROBIN}}))
    (root / "directory.json").write_text(json.dumps({"addresses": [ROBIN, PRIYA, OWEN]}))
    first = _mail("<t@corp.test>", PRIYA, ROBIN, "Mon, 06 Jan 2025 09:00:00 +0000")
    newer = (
        f"From MAILER-DAEMON Mon Jan  6 10:00:00 2025\nFrom: Owen Ó <{OWEN}>\n"
        f"To: Róbin Ñ <{ROBIN}>\nSubject: Plan\nMessage-ID: <o@corp.test>\n"
        "X-Thread-ID: <t@corp.test>\nDate: Mon, 06 Jan 2025 10:00:00 +0000\n"
        "Content-Type: text/plain; charset=utf-8\n\nhi\n\n"
    )
    (root / "inbox.mbox").write_bytes((first + newer).encode())
    assert resolve_recipients(
        "mail_server_reply_mail", {"input": {"thread_id": "<t@corp.test>", "body": "sounds good"}}, "target_agent"
    ) == [OWEN]
