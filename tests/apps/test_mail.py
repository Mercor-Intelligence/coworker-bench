"""Mail under concurrent callers, and who a caller may send as."""

from __future__ import annotations

import asyncio
import json
import mailbox
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

pytest.importorskip("fastmcp")
MAIL = Path(__file__).resolve().parents[2] / "src" / "coworker_bench" / "environment" / "apps" / "mail"
sys.path.insert(0, str(MAIL))
# Mail reads its data folder once, at import, so every test shares one folder and resets it.
ROOT = Path(tempfile.mkdtemp(prefix="mail-test-"))
os.environ["APP_MAIL_DATA_ROOT"] = str(ROOT)
os.environ["COORDINATOR_ROOT"] = str(ROOT / "no-coordinator")
PEOPLE = {"a": "a@x.com", "b": "b@x.com", "c": "c@x.com"}


TOOLS = (
    "forward_mail",
    "list_mails",
    "open_attachment",
    "read_mail",
    "reply_all_mail",
    "reply_mail",
    "save_attachment",
    "search_mail",
    "send_mail",
)


@pytest.fixture(autouse=True)
def stamped_calls(monkeypatch):
    """Call each tool as the server does:"""
    import functools
    import importlib

    import main  # noqa: F401  the server registers the tools as they are, before they are wrapped here
    from app_kit.caller import calling_as

    def stamped(tool):
        @functools.wraps(tool)
        async def call(*args, caller_actor_id=None, **kwargs):
            with calling_as(caller_actor_id):
                result = await tool(*args, **kwargs)
            return " ".join(c.text for c in result.content)

        return call

    for name in TOOLS:
        module = importlib.import_module(f"tools.{name}")
        monkeypatch.setattr(module, name, stamped(getattr(module, name)))


@pytest.fixture
def mbox():
    shutil.rmtree(ROOT)
    ROOT.mkdir()
    (ROOT / "identities.json").write_text(json.dumps({k: {"email": v} for k, v in PEOPLE.items()}))
    path = ROOT / "inbox.mbox"
    path.touch()
    return path


def stored(path: Path) -> list[mailbox.mboxMessage]:
    return list(mailbox.mbox(str(path)))


def mail_id(result: str) -> str:
    return json.loads(result)["id"]


def send(sender: str, to: str, subject: str, *, as_email: str | None = None):
    from models.mail import SendMailInput
    from tools.send_mail import send_mail

    return send_mail(
        SendMailInput(from_email=as_email or PEOPLE[sender], to_email=to, subject=subject, body="hi"),
        caller_actor_id=sender,
    )


def test_mails_sent_at_the_same_moment_are_all_stored(mbox):
    from models.mail import ReplyMailInput
    from tools.list_mails import list_mails
    from tools.reply_mail import reply_mail

    first_id = mail_id(asyncio.run(send("a", "b@x.com", "start")))

    async def run():
        calls = []
        for i in range(60):
            calls.append(send("abc"[i % 3], PEOPLE["abc"[(i + 1) % 3]], f"m{i}"))
            if i % 10 == 0:
                calls.append(reply_mail(ReplyMailInput(original_mail_id=first_id, body=f"r{i}"), caller_actor_id="b"))
                calls.append(list_mails(limit=5, caller_actor_id="c"))
        return await asyncio.gather(*calls, return_exceptions=True)

    results = asyncio.run(run())
    failed = [r for r in results if isinstance(r, Exception) or "Error" in str(r) or "busy" in str(r)]
    assert failed == []
    subjects = [m["Subject"] for m in stored(mbox)]
    assert sorted(s for s in subjects if s.startswith("m")) == sorted(f"m{i}" for i in range(60))
    assert subjects.count("Re: start") == 6


def test_a_caller_cannot_send_as_someone_else(mbox):
    """A send with another person's address as `from_email`, such as c@x.com, must be refused and store
    nothing, so it does not show up as c's own mail.
    """
    result = asyncio.run(send("a", "b@x.com", "spoof", as_email="c@x.com"))
    assert "you can only send from your own address, a@x.com" in result
    assert stored(mbox) == []


def test_a_caller_may_send_as_themselves_in_any_case(mbox):
    assert '"id": "<' in asyncio.run(send("a", "b@x.com", "mine", as_email="A@X.com"))
    assert [m["Subject"] for m in stored(mbox)] == ["mine"]


def test_with_no_known_caller_the_given_sender_is_kept(mbox):
    (ROOT / "identities.json").unlink()
    assert '"id": "<' in asyncio.run(send("a", "b@x.com", "free", as_email="c@x.com"))
    assert stored(mbox)[0]["From"] == "c@x.com"


def test_a_reply_still_goes_out_as_the_caller(mbox):
    from models.mail import ReplyMailInput
    from tools.reply_mail import reply_mail

    first_id = mail_id(asyncio.run(send("a", "b@x.com", "ask")))
    reply = asyncio.run(reply_mail(ReplyMailInput(original_mail_id=first_id, body="ok"), caller_actor_id="b"))
    assert '"id": "<' in reply
    assert [(m["From"], m["To"]) for m in stored(mbox)] == [("a@x.com", "b@x.com"), ("b@x.com", "a@x.com")]


@pytest.mark.parametrize("identities", [True, False])
def test_a_caller_who_cannot_be_resolved_cannot_reply_or_forward(mbox, identities):
    """With no caller stamped (and, in one case, no identities file) there is no address to send from, so each
    tool refuses and stores nothing.
    """
    from models.mail import ForwardMailInput, ReplyMailInput
    from tools.forward_mail import forward_mail
    from tools.reply_all_mail import reply_all_mail
    from tools.reply_mail import reply_mail

    first_id = mail_id(asyncio.run(send("a", "b@x.com", "ask")))
    if not identities:
        (ROOT / "identities.json").unlink()
    stored_before = len(stored(mbox))
    reply = ReplyMailInput(original_mail_id=first_id, body="ok")
    forward = ForwardMailInput(original_mail_id=first_id, to_email="c@x.com")
    for action, result in (
        ("reply", asyncio.run(reply_mail(reply))),
        ("reply all", asyncio.run(reply_all_mail(reply))),
        ("forward", asyncio.run(forward_mail(forward))),
    ):
        assert result == (
            f"Error (no_caller): Cannot {action}: your mailbox could not be identified, "
            "so there is no address to send from."
        )
    assert len(stored(mbox)) == stored_before


def _seed_private_mail(path: Path) -> str:
    from email.message import EmailMessage

    box = mailbox.mbox(str(path))
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "b@x.com", "c@x.com", "between us"
    msg["Message-ID"], msg["Date"] = "<private@x.com>", "Mon, 06 Jan 2025 09:00:00 +0000"
    msg.set_content("we will undercut a's quote by 10%")
    box.add(msg)
    box.flush()
    box.close()
    return "<private@x.com>"


def test_a_mail_you_cannot_read_cannot_be_forwarded_or_replied_to(mbox):
    """read_mail says "not found" for a mail the caller cannot read, so forward_mail, reply_mail and
    reply_all_mail must each say the mail is not found, as for a wrong id. They must not send the private
    body to a or put a into the thread.
    """
    from models.mail import ForwardMailInput, ReplyMailInput
    from tools.forward_mail import forward_mail
    from tools.read_mail import read_mail
    from tools.reply_all_mail import reply_all_mail
    from tools.reply_mail import reply_mail

    private = _seed_private_mail(mbox)
    assert "undercut" not in asyncio.run(read_mail(private, caller_actor_id="a"))
    not_found = f"Error (not_found): Original mail not found with ID: {private}"
    assert (
        asyncio.run(forward_mail(ForwardMailInput(original_mail_id=private, to_email="a@x.com"), caller_actor_id="a"))
        == not_found
    )
    for tool in (reply_mail, reply_all_mail):
        assert (
            asyncio.run(tool(ReplyMailInput(original_mail_id=private, body="me too"), caller_actor_id="a")) == not_found
        )
    assert (
        asyncio.run(reply_all_mail(ReplyMailInput(thread_id=private, body="me too"), caller_actor_id="a"))
        == f"Error (not_found): No mail found in thread: {private}"
    )
    assert len(stored(mbox)) == 1
    # A party to the mail still can.
    assert '"id": "<' in asyncio.run(
        forward_mail(ForwardMailInput(original_mail_id=private, to_email="a@x.com"), caller_actor_id="c")
    )
    assert '"id": "<' in asyncio.run(
        reply_all_mail(ReplyMailInput(original_mail_id=private, body="ok"), caller_actor_id="c")
    )


def test_a_bccd_person_can_see_the_mail_but_no_one_else_sees_the_bcc(mbox):
    """A Bcc'd person must be able to find the mail. c is Bcc'd and woken, so list_mails and read_mail must
    show it to c, and only the sender sees the Bcc list.
    """
    from models.mail import SearchMailInput, SendMailInput
    from tools.list_mails import list_mails
    from tools.read_mail import read_mail
    from tools.search_mail import search_mail
    from tools.send_mail import send_mail

    sent = asyncio.run(
        send_mail(
            SendMailInput(
                from_email="a@x.com", to_email="b@x.com", bcc="c@x.com", subject="heads up", body="the offer is 40k"
            ),
            caller_actor_id="a",
        )
    )
    sent_id = mail_id(sent)
    assert sent_id in asyncio.run(list_mails(caller_actor_id="c"))
    assert sent_id in asyncio.run(search_mail(SearchMailInput(subject="heads up"), caller_actor_id="c"))
    as_c = asyncio.run(read_mail(sent_id, caller_actor_id="c"))
    assert "the offer is 40k" in as_c and "BCC: c@x.com\n" in as_c
    assert "BCC" not in asyncio.run(read_mail(sent_id, caller_actor_id="b"))
    assert "BCC: c@x.com\n" in asyncio.run(read_mail(sent_id, caller_actor_id="a"))


def test_a_caller_with_no_mailbox_sees_no_mail_and_cannot_send(mbox):
    """A stamped caller that identities.json does not list must see no mail and must not be able to send. It
    must not resolve to "no caller", which would turn off all scoping.
    """
    from tools.list_mails import list_mails
    from tools.read_mail import read_mail

    private = mail_id(asyncio.run(send("a", "b@x.com", "salaries")))
    assert "salaries" not in asyncio.run(list_mails(caller_actor_id="stranger"))
    assert "salaries" not in asyncio.run(read_mail(private, caller_actor_id="stranger"))
    out = asyncio.run(send("stranger", "b@x.com", "hi", as_email="a@x.com"))
    assert "no mailbox" in out and "Mail ID:" not in out
    assert [m["Subject"] for m in stored(mbox)] == ["salaries"]


def test_the_world_may_still_send_as_a_coworker(mbox):
    assert '"id": "<' in asyncio.run(send("coordinator", "b@x.com", "notice", as_email="a@x.com"))
    assert '"id": "<' in asyncio.run(send("coordinator__it_desk", "b@x.com", "outage", as_email="c@x.com"))


def test_a_reply_by_thread_skips_mail_the_caller_cannot_read(mbox):
    """A reply by thread_id must answer the newest mail the caller can read. When b answers c alone in a thread
    a is in, a's reply by thread must not say "No mail found in thread".
    """
    from models.mail import ReplyMailInput
    from tools.reply_all_mail import reply_all_mail
    from tools.reply_mail import reply_mail

    root = mail_id(asyncio.run(send("c", "a@x.com, b@x.com", "Plan")))
    asyncio.run(reply_mail(ReplyMailInput(original_mail_id=root, body="just between us"), caller_actor_id="b"))
    assert stored(mbox)[-1]["To"] == "c@x.com"  # b's answer is hidden from a

    for tool in (reply_all_mail, reply_mail):
        out = asyncio.run(tool(ReplyMailInput(thread_id=root, body="sounds good"), caller_actor_id="a"))
        assert '"id": "<' in out, out
    first_answer = stored(mbox)[-2]
    assert first_answer["In-Reply-To"] == root and "c@x.com" in first_answer["To"]


def test_one_rule_for_which_thread_a_mail_is_in(mbox):
    """A mail is in thread T when its X-Thread-ID is T, or it has none and its Message-ID is T."""
    from email.message import EmailMessage

    from models.mail import ReplyMailInput, SearchMailInput, SendMailInput
    from tools.read_mail import read_mail
    from tools.reply_mail import reply_mail
    from tools.search_mail import search_mail
    from tools.send_mail import send_mail

    root = EmailMessage()  # a seed with no X-Thread-ID
    root["From"], root["To"], root["Subject"] = "b@x.com", "a@x.com", "Thursday slot"
    root["Message-ID"], root["Date"] = "<root@x.com>", "Mon, 06 Jan 2025 09:00:00 +0000"
    root.set_content("Can we print Thursday?")
    box = mailbox.mbox(str(mbox))
    box.add(root)
    box.flush()
    box.close()

    found = asyncio.run(search_mail(SearchMailInput(thread_id="<root@x.com>"), caller_actor_id="a"))
    assert "<root@x.com>" in found and "Thursday slot" in found, found

    answer = mail_id(
        asyncio.run(
            send_mail(
                SendMailInput(
                    from_email="a@x.com",
                    to_email="b@x.com",
                    subject="Re: Thursday slot",
                    body="Thursday works.",
                    in_reply_to="<root@x.com>",
                ),
                caller_actor_id="a",
            )
        )
    )
    assert "Thread ID: <root@x.com>" in asyncio.run(read_mail(answer, caller_actor_id="a"))
    assert answer in asyncio.run(search_mail(SearchMailInput(thread_id="<root@x.com>"), caller_actor_id="b"))

    # The answer is the thread's newest mail, so b's reply by thread answers it, and goes to a.
    asyncio.run(reply_mail(ReplyMailInput(thread_id="<root@x.com>", body="Great."), caller_actor_id="b"))
    reply = stored(mbox)[-1]
    assert reply["In-Reply-To"] == answer and reply["X-Thread-ID"] == "<root@x.com>"


def test_an_answer_to_an_answer_stays_in_the_first_thread(mbox):
    from models.mail import SendMailInput
    from tools.send_mail import send_mail

    first = mail_id(asyncio.run(send("a", "b@x.com", "Plan")))
    second = mail_id(
        asyncio.run(
            send_mail(
                SendMailInput(
                    from_email="b@x.com", to_email="a@x.com", subject="Re: Plan", body="ok", in_reply_to=first
                ),
                caller_actor_id="b",
            )
        )
    )
    asyncio.run(
        send_mail(
            SendMailInput(
                from_email="a@x.com", to_email="b@x.com", subject="Re: Plan", body="good", in_reply_to=second
            ),
            caller_actor_id="a",
        )
    )
    assert [m["X-Thread-ID"] for m in stored(mbox)] == [first, first, first]


def _answer(caller: str, to: str, in_reply_to: str, **fields) -> str:
    from models.mail import SendMailInput
    from tools.send_mail import send_mail

    mail = SendMailInput(
        from_email=PEOPLE[caller], to_email=to, subject="Re: Plan", body="ok", in_reply_to=in_reply_to, **fields
    )
    return mail_id(asyncio.run(send_mail(mail, caller_actor_id=caller)))


def test_an_answer_carries_the_answered_mails_references_and_its_id(mbox):
    first = mail_id(asyncio.run(send("a", "b@x.com", "Plan")))
    second = _answer("b", "a@x.com", first)
    _answer("a", "b@x.com", second)
    assert [m["References"] for m in stored(mbox)] == [None, first, f"{first} {second}"]


def test_an_answer_that_names_its_references_keeps_them(mbox):
    first = mail_id(asyncio.run(send("a", "b@x.com", "Plan")))
    second = _answer("b", "a@x.com", first)
    _answer("a", "b@x.com", second, references=["<other@x.com>"])
    assert stored(mbox)[-1]["References"] == f"<other@x.com> {second}"


def test_parent_lookup_only_returns_mail_visible_to_the_caller(mbox):
    from app_kit.caller import calling_as
    from tools.send_mail import _answered

    parent_id = mail_id(asyncio.run(send("a", "b@x.com", "Plan")))
    messages = stored(mbox)
    with calling_as("b"):
        assert _answered(messages, parent_id) is messages[0]
    with calling_as("c"):
        assert _answered(messages, parent_id) is None


def test_an_answer_to_a_mail_that_is_not_stored_references_only_that_mail(mbox):
    _answer("a", "b@x.com", "<gone@x.com>")
    assert stored(mbox)[-1]["References"] == "<gone@x.com>"


def test_a_bounce_stays_out_of_the_thread(mbox):
    """A bounce answers the mail it bounces but is not in its thread. In the thread it would be the newest
    mail: b could not reply by thread (the bounce is hidden from b), and a's own reply by thread would go to
    the mailer-daemon.
    """
    from models.mail import ReplyMailInput, SendMailInput
    from tools.reply_mail import reply_mail
    from tools.send_mail import send_mail

    (ROOT / "directory.json").write_text(json.dumps({"addresses": list(PEOPLE.values())}))
    root = mail_id(asyncio.run(send("a", "b@x.com", "Plan")))
    asyncio.run(
        send_mail(
            SendMailInput(
                from_email="a@x.com",
                to_email=["b@x.com", "ghost@x.com"],
                subject="Re: Plan",
                body="also",
                thread_id=root,
            ),
            caller_actor_id="a",
        )
    )
    bounce = stored(mbox)[-1]
    assert bounce["From"].startswith("mailer-daemon@") and bounce["X-Thread-ID"] == bounce["Message-ID"]

    assert '"id": "<' in asyncio.run(reply_mail(ReplyMailInput(thread_id=root, body="ok"), caller_actor_id="b"))
    assert '"id": "<' in asyncio.run(reply_mail(ReplyMailInput(thread_id=root, body="noted"), caller_actor_id="a"))
    assert stored(mbox)[-1]["To"] == "b@x.com"


def test_a_display_name_with_a_comma_keeps_its_address(mbox):
    """A display name with a comma must keep its address. `"Whitlow, Dana" <dana@x>` must stay one address, so
    the person named that way can see the mail and reply-all to it is accepted.
    """
    from email.message import EmailMessage

    from models.mail import ReplyMailInput
    from tools.list_mails import list_mails
    from tools.read_mail import read_mail
    from tools.reply_all_mail import reply_all_mail

    seed = EmailMessage()
    seed["From"] = "c@x.com"
    seed["To"] = '"Ashby, Ann" <a@x.com>, "Bell, Bo" <b@x.com>'
    seed["Subject"] = "Proof timing"
    seed["Message-ID"] = "<q1@x.com>"
    seed["Date"] = "Mon, 06 Jan 2025 09:00:00 +0000"
    seed.set_content("hi")
    box = mailbox.mbox(str(mbox))
    box.add(seed)
    box.flush()
    box.close()

    assert "Proof timing" in asyncio.run(list_mails(caller_actor_id="b"))
    assert "Proof timing" in asyncio.run(read_mail("<q1@x.com>", caller_actor_id="b"))
    out = asyncio.run(reply_all_mail(ReplyMailInput(original_mail_id="<q1@x.com>", body="ok"), caller_actor_id="a"))
    assert '"id": "<' in out, out
    reply = stored(mbox)[-1]
    assert "b@x.com" in f"{reply['To']} {reply['Cc']}"


def test_a_bare_search_date_is_a_day_on_the_worlds_clock(mbox):
    """A bare search date must be a day on the world's clock. In a world whose clock runs at +09:00, a mail the
    agent sees dated "Mon, 06 Jan 2025 08:00:00 +0900" must be found after 2025-01-06.
    """
    from email.message import EmailMessage

    from models.mail import SearchMailInput
    from tools.search_mail import search_mail

    clock = ROOT / "no-coordinator" / "checkpoint_observations"
    clock.mkdir(parents=True)
    (clock / "clock.json").write_text(json.dumps({"mode": "virtual", "virtual_now": "2025-01-06T10:00:00+09:00"}))
    seed = EmailMessage()
    seed["From"], seed["To"], seed["Subject"] = "b@x.com", "a@x.com", "Morning numbers"
    seed["Message-ID"], seed["Date"] = "<k1@x.com>", "Mon, 06 Jan 2025 08:00:00 +0900"
    seed.set_content("hi")
    box = mailbox.mbox(str(mbox))
    box.add(seed)
    box.flush()
    box.close()

    def found(**dates):
        return "Morning numbers" in asyncio.run(search_mail(SearchMailInput(**dates), caller_actor_id="a"))

    assert found(after_date="2025-01-06")
    assert not found(before_date="2025-01-05")
    assert found(after_date="2025-01-06T07:30:00")  # 07:30 local, not 07:30 UTC
    assert not found(after_date="2025-01-06T08:30:00")
    assert found(after_date="2025-01-05T22:00:00+00:00")  # an explicit zone is kept


def test_a_bare_before_date_takes_in_the_whole_local_day(mbox):
    """A bare before_date must take in the whole local day. `fromisoformat` reads "2025-01-06" as midnight, so
    the end-of-day rule must still apply and before_date="2025-01-06" must keep that morning's mail, as the
    field says a date alone means the end of that day.
    """
    from email.message import EmailMessage

    from models.mail import SearchMailInput
    from tools.search_mail import search_mail

    clock = ROOT / "no-coordinator" / "checkpoint_observations"
    clock.mkdir(parents=True, exist_ok=True)
    (clock / "clock.json").write_text(json.dumps({"mode": "virtual", "virtual_now": "2025-01-06T10:00:00+09:00"}))
    seed = EmailMessage()
    seed["From"], seed["To"], seed["Subject"] = "b@x.com", "a@x.com", "Morning numbers"
    seed["Message-ID"], seed["Date"] = "<k2@x.com>", "Mon, 06 Jan 2025 08:00:00 +0900"
    seed.set_content("hi")
    box = mailbox.mbox(str(mbox))
    box.add(seed)
    box.flush()
    box.close()

    def found(**dates):
        return "Morning numbers" in asyncio.run(search_mail(SearchMailInput(**dates), caller_actor_id="a"))

    assert found(before_date="2025-01-06")
    assert found(after_date="2025-01-06", before_date="2025-01-06")
    assert not found(before_date="2025-01-06T07:30:00")  # a time is kept as given


def test_the_server_scopes_a_call_to_the_stamped_caller(mbox):
    """No tool shows `caller_actor_id`; the kit takes the stamp off and binds it, so the stamped caller is who
    reads. A call with no stamp, or one from outside the cast, is refused. A send with no from_email goes
    out from the caller's own address.
    """
    from fastmcp import Client
    from main import mcp

    async def call(tool: str, arguments: dict, caller: str | None):
        async with Client(mcp) as client:
            stamp = {} if caller is None else {"caller_actor_id": caller}
            result = await client.call_tool(tool, {**arguments, **stamp}, raise_on_error=False)
            return "".join(getattr(part, "text", "") for part in result.content)

    async def run():
        async with Client(mcp) as client:
            listed = {t.name: t for t in await client.list_tools()}
        assert not any("caller_actor_id" in json.dumps(t.inputSchema) for t in listed.values())
        sent = await call(
            "send_mail",
            {"input": {"from_email": "a@x.com", "to_email": "b@x.com", "subject": "for b only", "body": "hi"}},
            "a",
        )
        assert json.loads(sent)["id"].startswith("<")
        defaulted = await call(
            "send_mail", {"input": {"to_email": "b@x.com", "subject": "no sender given", "body": "hi"}}, "a"
        )
        assert json.loads(defaulted)["changed"] is True
        assert stored(mbox)[-1]["From"] == "a@x.com"
        for caller in (None, "ghost"):
            assert (await call("list_mails", {}, caller)).startswith("Error (no_caller): ")
        assert "for b only" in await call("list_mails", {}, "b")
        assert "for b only" not in await call("list_mails", {}, "c")
        spoof = await call(
            "send_mail",
            {"input": {"from_email": "c@x.com", "to_email": "b@x.com", "subject": "spoof", "body": "hi"}},
            "a",
        )
        assert "you can only send from your own address, a@x.com" in spoof

    asyncio.run(run())


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("read_mail", {"mail_id": "<private@x.com>"}),
        ("open_attachment", {"mail_id": "<private@x.com>", "name": "a.pdf"}),
        ("save_attachment", {"mail_id": "<nope@x.com>", "name": "a.pdf", "dest_path": "/a.pdf"}),
    ],
)
def test_a_mail_the_caller_cannot_see_is_a_refusal_the_world_reads_as_one(mbox, tool, arguments):
    """Reading, opening or saving from a mail that is missing or not the caller's is refused, and the
    world's rule says it did not take effect: from the envelope, and from the text alone as an
    archived run recorded it."""
    from fastmcp import Client
    from main import mcp
    from world_contract.envelope import outcome, refusal

    _seed_private_mail(mbox)

    async def go():
        async with Client(mcp) as client:
            return await client.call_tool(tool, {**arguments, "caller_actor_id": "a"}, raise_on_error=False)

    result = asyncio.run(go())
    text = result.content[0].text
    assert result.is_error and "not found" in text, text
    assert outcome(f"mail_server_{tool}", result.structured_content, text).ok is False
    message = result.structured_content["error"]["message"]
    assert refusal(f"mail_server_{tool}", message) is not None, message


# The probe task's mail directory and identities, as the compiler writes them for its list
# (tests/test_mail_distribution_lists.py holds the compiler to these): a list with the agent, Mira and
# Uma on it, and Chen, who owns a mailbox but is not on the list.
ANALYST, MIRA, CHEN, UMA = (
    "analyst@probeworks.example",
    "mira.okafor@probeworks.example",
    "chen.zhao@probeworks.example",
    "uma.reyes@probeworks.example",
)
LIST = "probe-list@probeworks.example"


@pytest.fixture
def probe_list(mbox):
    (ROOT / "identities.json").write_text(
        json.dumps(
            {
                "target_agent": {"email": ANALYST},
                "mira_vca": {"email": MIRA},
                "chen_vca": {"email": CHEN},
                "uma_vca": {"email": UMA},
            }
        )
    )
    (ROOT / "directory.json").write_text(
        json.dumps({"addresses": sorted([ANALYST, MIRA, CHEN, UMA, LIST]), "lists": {LIST: [ANALYST, MIRA, UMA]}})
    )
    return mbox


def _sees(caller: str, mail: str, words: str) -> tuple[bool, bool, bool]:
    from models.mail import SearchMailInput
    from tools.list_mails import list_mails
    from tools.read_mail import read_mail
    from tools.search_mail import search_mail

    return (
        mail in asyncio.run(list_mails(caller_actor_id=caller)),
        mail in asyncio.run(search_mail(SearchMailInput(subject="Q3"), caller_actor_id=caller)),
        words in asyncio.run(read_mail(mail, caller_actor_id=caller)),
    )


@pytest.mark.parametrize("sender", ["target_agent", "uma_vca"])
def test_every_list_member_sees_a_mail_to_the_list_and_no_one_else_does(probe_list, sender):
    from models.mail import SendMailInput
    from tools.send_mail import send_mail

    address = {"target_agent": ANALYST, "uma_vca": UMA}[sender]
    sent = asyncio.run(
        send_mail(
            SendMailInput(from_email=address, to_email=LIST, subject="Q3 numbers", body="the Q3 numbers are in"),
            caller_actor_id=sender,
        )
    )
    mail = mail_id(sent)
    assert [m["To"] for m in stored(probe_list)] == [LIST]  # stored once, to the list
    for member in ("target_agent", "mira_vca", "uma_vca"):
        assert _sees(member, mail, "the Q3 numbers are in") == (True, True, True), member
    assert _sees("chen_vca", mail, "the Q3 numbers are in") == (False, False, False)


def test_replies_on_a_list_mail_go_to_the_sender_or_to_everyone_on_it(probe_list):
    """Mira's reply goes to the agent alone; her reply-all to the agent and the list, so Uma sees it and Chen
    does not. The agent's reply to its own list mail goes to the list again. Chen, off the list, cannot
    answer it at all.
    """
    from models.mail import ReplyMailInput, SendMailInput
    from tools.reply_all_mail import reply_all_mail
    from tools.reply_mail import reply_mail
    from tools.send_mail import send_mail

    first = mail_id(
        asyncio.run(
            send_mail(
                SendMailInput(from_email=ANALYST, to_email=LIST, subject="Q3 numbers", body="numbers attached"),
                caller_actor_id="target_agent",
            )
        )
    )
    answer = ReplyMailInput(original_mail_id=first, body="looks right")
    private = mail_id(asyncio.run(reply_mail(answer, caller_actor_id="mira_vca")))
    to_all = mail_id(asyncio.run(reply_all_mail(answer, caller_actor_id="mira_vca")))
    again = mail_id(
        asyncio.run(reply_mail(ReplyMailInput(original_mail_id=first, body="one more"), caller_actor_id="target_agent"))
    )
    sent = {m["Message-ID"]: (m["To"], m["Cc"]) for m in stored(probe_list)}
    assert sent[private] == (ANALYST, None)
    assert sent[to_all] == (ANALYST, LIST)
    assert sent[again] == (LIST, None)
    assert _sees("uma_vca", to_all, "looks right") == (True, True, True)
    assert _sees("uma_vca", private, "looks right") == (False, False, False)
    assert _sees("chen_vca", to_all, "looks right") == (False, False, False)

    for tool in (reply_mail, reply_all_mail):
        assert asyncio.run(tool(answer, caller_actor_id="chen_vca")).startswith("Error (")
    assert len(stored(probe_list)) == 4


# The agent's code can write the shared drive while a call runs; this app runs as root. `outside`
# stands in for the world's private app data.


@pytest.fixture
def drive(tmp_path, monkeypatch):
    shared, outside = tmp_path / "shared", tmp_path / "apps_data"
    shared.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("SECRET")
    table = tmp_path / "fs_tenancy.json"
    table.write_text(json.dumps({k: [{"prefix": "/", "physical": str(shared)}] for k in PEOPLE}))
    monkeypatch.setenv("ACTOR_FS_TENANCY", str(table))
    return shared, outside


def swap_after_check(monkeypatch, path: Path, target: Path) -> None:
    """Let the path check pass on what is there, then put a symlink to `target` in its place."""
    from mcp_tenancy import tenancy

    real = tenancy.resolve_virtual_path

    def resolve_then_swap(*args, **kwargs):
        resolved = real(*args, **kwargs)
        if not path.is_symlink():
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            path.symlink_to(target)
        return resolved

    monkeypatch.setattr(tenancy, "resolve_virtual_path", resolve_then_swap)


def send_with(path: str):
    from models.mail import SendMailInput
    from tools.send_mail import send_mail

    return asyncio.run(
        send_mail(
            SendMailInput(
                from_email=PEOPLE["a"], to_email=PEOPLE["b"], subject="file", body="attached", attachments=[path]
            ),
            caller_actor_id="a",
        )
    )


def save(mail: str, name: str, dest: str):
    from tools.save_attachment import save_attachment

    return asyncio.run(save_attachment(mail, name, dest, caller_actor_id="b"))


def test_sending_refuses_an_attachment_swapped_for_a_link_after_the_check(mbox, drive, monkeypatch):
    shared, outside = drive
    (shared / "note.txt").write_text("mine")
    with monkeypatch.context() as m:
        swap_after_check(m, shared / "note.txt", outside / "secret.txt")
        try:
            send_with("/note.txt")
        except Exception:  # noqa: BLE001 - a failed call is a refusal too
            pass
    assert all(b"SECRET" not in data for _, data, _, _ in attached(mbox))


def attached(path: Path) -> list[tuple[str, bytes, str, str]]:
    from utils.attachments import iter_stored_attachments

    return [part for message in stored(path) for part in iter_stored_attachments(message)]


def test_saving_refuses_a_folder_swapped_for_a_link_after_the_check(mbox, drive, monkeypatch):
    shared, outside = drive
    (shared / "note.txt").write_text("mine")
    sent = mail_id(send_with("/note.txt"))
    (shared / "inbox").mkdir()
    with monkeypatch.context() as m:
        swap_after_check(m, shared / "inbox", outside)
        try:
            result = save(sent, "note.txt", "/inbox/secret.txt")
        except Exception as exc:  # noqa: BLE001
            result = repr(exc)
    assert "Saved" not in str(result), result
    assert (outside / "secret.txt").read_text() == "SECRET"


def test_ordinary_attachments_and_links_inside_the_drive_still_work(mbox, drive):
    shared, _ = drive
    (shared / "real").mkdir()
    (shared / "alias").symlink_to(shared / "real")
    (shared / "real" / "note.txt").write_text("mine")
    sent = mail_id(send_with("/alias/note.txt"))
    assert [(name, data) for name, data, _, _ in attached(mbox)] == [("note.txt", b"mine")]
    save(sent, "note.txt", "/alias/saved/copy.txt")
    assert (shared / "real" / "saved" / "copy.txt").read_text() == "mine"
    save(sent, "note.txt", "/real")
    assert (shared / "real" / "note.txt").read_text() == "mine"


def test_a_path_ending_in_a_slash_saves_inside_a_new_folder(mbox, drive):
    """`dest_path` ending in "/" names a folder. When the folder is not there yet it is made and the file keeps
    the attachment's own name, as for a folder that exists; no file is named after it.
    """
    shared, _ = drive
    (shared / "note.txt").write_text("mine")
    sent = mail_id(send_with("/note.txt"))
    saved = json.loads(save(sent, "note.txt", "/reports/"))
    assert (shared / "reports").is_dir()
    assert (shared / "reports" / "note.txt").read_text() == "mine"
    assert saved["id"] == "/reports/note.txt"


def test_save_attachment_names_only_tools_the_world_has(mbox):
    from fastmcp import Client
    from main import mcp

    async def described() -> str:
        async with Client(mcp) as client:
            return next(t.description for t in await client.list_tools() if t.name == "save_attachment")

    text = asyncio.run(described())
    assert "PDF" not in text and "document" not in text


def _clock(state: dict) -> None:
    clock = ROOT / "no-coordinator" / "checkpoint_observations"
    clock.mkdir(parents=True, exist_ok=True)
    (clock / "clock.json").write_text(json.dumps(state))


def test_a_bare_search_date_is_read_in_the_worlds_time_zone(mbox):
    """A date with no zone is a day where the workplace is (`time_zone`), even when the clock's `virtual_now`
    is written in UTC. A mail sent at 21:00 New York time on 8 March is on the 8th.
    """
    from email.message import EmailMessage

    from models.mail import SearchMailInput
    from tools.search_mail import search_mail

    _clock({"mode": "virtual", "virtual_now": "2027-03-09T13:30:00+00:00", "time_zone": "America/New_York"})
    seed = EmailMessage()
    seed["From"], seed["To"], seed["Subject"] = "b@x.com", "a@x.com", "Late note"
    seed["Message-ID"], seed["Date"] = "<late@x.com>", "Mon, 08 Mar 2027 21:00:00 -0500"
    seed.set_content("hi")
    box = mailbox.mbox(str(mbox))
    box.add(seed)
    box.flush()
    box.close()

    def found(**dates):
        return "Late note" in asyncio.run(search_mail(SearchMailInput(**dates), caller_actor_id="a"))

    assert found(before_date="2027-03-08")
    assert not found(after_date="2027-03-09")
    assert found(after_date="2027-03-08T20:30:00")  # 20:30 in New York
    shutil.rmtree(ROOT / "no-coordinator")


def test_the_mailbox_is_inbox_mbox_whatever_else_is_in_the_folder(mbox):
    """One rule for which file is the mailbox, the one the compiler and the grader use: `inbox.mbox`, else the
    first `.mbox` by name in the mail folder itself.
    """
    from utils.path import get_mbox_path

    for name in ("a.mbox", "z.mbox"):
        (ROOT / name).touch()
    (ROOT / "old").mkdir()
    (ROOT / "old" / "0.mbox").touch()
    assert get_mbox_path() == str(ROOT / "inbox.mbox")
    mbox.unlink()
    assert get_mbox_path() == str(ROOT / "a.mbox")
    for name in ("a.mbox", "z.mbox"):
        (ROOT / name).unlink()
    assert get_mbox_path() == str(ROOT / "sent.mbox")  # a folder inside is never the mailbox


def test_a_bounce_says_nothing_about_mail_the_caller_cannot_read(mbox):
    """Whether a send bounces must not tell the caller who is named in mail it cannot read. An address that
    appears only in b's private mail bounces for a, like any unknown address, and is delivered for b, who
    can read that mail.
    """
    from email.message import EmailMessage

    (ROOT / "directory.json").write_text(json.dumps({"addresses": list(PEOPLE.values())}))
    box = mailbox.mbox(str(mbox))
    private = EmailMessage()
    private["From"], private["To"], private["Subject"] = "b@x.com", "headhunter@rival.example", "my CV"
    private["Message-ID"], private["Date"] = "<cv@x.com>", "Mon, 06 Jan 2025 09:00:00 +0000"
    private.set_content("attached")
    box.add(private)
    box.flush()
    box.close()

    for address in ("headhunter@rival.example", "nobody@rival.example"):
        assert "NOT delivered" in asyncio.run(send("a", address, "hi"))
    assert "NOT delivered" not in asyncio.run(send("b", "headhunter@rival.example", "hi"))


def test_a_caller_with_no_mailbox_is_told_so(mbox):
    """The server refuses a caller identities.json does not list. It may be a real coworker with no mailbox, so
    the refusal says that, not that they are no one.
    """
    from fastmcp import Client
    from main import mcp

    async def call() -> str:
        async with Client(mcp) as client:
            result = await client.call_tool("list_mails", {"caller_actor_id": "dana_vca"}, raise_on_error=False)
            return "".join(getattr(part, "text", "") for part in result.content)

    assert asyncio.run(call()) == "Error (no_caller): dana_vca has no mailbox in this workplace."


def test_a_folder_path_over_an_existing_file_is_refused(mbox, drive):
    """`dest_path` "/x/" names a folder. When /x is a file, the save is refused as bad input on `dest_path`,
    and the file is left as it was.
    """
    from fastmcp import Client
    from main import mcp

    shared, _ = drive
    (shared / "note.txt").write_text("mine")
    sent = mail_id(send_with("/note.txt"))
    (shared / "x").write_text("keep")

    async def call():
        async with Client(mcp) as client:
            return await client.call_tool(
                "save_attachment",
                {"mail_id": sent, "name": "note.txt", "dest_path": "/x/", "caller_actor_id": "b"},
                raise_on_error=False,
            )

    result = asyncio.run(call())
    assert result.is_error
    assert result.structured_content["error"]["code"] == "invalid_input"
    assert result.structured_content["error"]["field"] == "dest_path"
    assert (shared / "x").read_text() == "keep"


@pytest.mark.parametrize("dest", ["/x/note.txt", "/x/sub/"])
def test_a_path_that_runs_through_a_file_is_refused_and_names_the_file(mbox, drive, dest):
    """When a name on the way to `dest_path` is a file, the save is refused as bad input on `dest_path`, naming
    that file, not answered as a failure of the app.
    """
    from fastmcp import Client
    from main import mcp

    shared, _ = drive
    (shared / "note.txt").write_text("mine")
    sent = mail_id(send_with("/note.txt"))
    (shared / "x").write_text("keep")

    async def call():
        async with Client(mcp) as client:
            return await client.call_tool(
                "save_attachment",
                {"mail_id": sent, "name": "note.txt", "dest_path": dest, "caller_actor_id": "b"},
                raise_on_error=False,
            )

    result = asyncio.run(call())
    assert result.is_error
    assert result.structured_content["error"] == {
        "code": "invalid_input",
        "message": f"Cannot save to {dest}: /x is a file, not a folder.",
        "field": "dest_path",
    }
    assert (shared / "x").read_text() == "keep"
