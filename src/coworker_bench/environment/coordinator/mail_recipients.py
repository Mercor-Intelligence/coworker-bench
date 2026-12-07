"""Resolve who a mail write call delivers to, so trigger selectors can condition on delivery.

Reply tools take their recipient from the thread, so the address never appears in the call arguments.
The middleware stamps `resolved_recipients` onto the recorded observation of every mail write call;
once the call took effect it swaps in the recipients the mail app's answer names (`delivered_recipients`),
because a reply by `thread_id` answers whichever mail is newest when the app runs it.

Semantics mirror the mail server (which message a reply answers is exactly one of `original_mail_id`
or `thread_id`):
  send/forward -> the call's to_email + cc + bcc
  reply        -> the original From, unless the caller replies to their own message: then every
                  original To except the caller, or the From when that leaves no one
  reply_all    -> the original From + To + Cc, minus the caller, deduped
The delivery layer drops the sender, so a reply to one's own mail resolved back to oneself would never
wake the original recipient. The caller's address comes from the same task-seeded identities.json the
mail server uses; with none, the server refuses the reply or forward and the call has no recipients.

The mbox is read read-only, at the path the mail server resolves from its own env (held by the gateway):
APP_MAIL_DATA_ROOT or APP_APPS_DATA_ROOT/mail, then `world_contract.mailfmt.mailbox_name`, falling back to
APP_MAIL_MBOX_FILENAME. Every failure returns None: resolution must never break or delay a tool call.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from email.utils import getaddresses, parsedate_to_datetime

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import MAIL_DELIVERY_TOOLS
from coworker_bench.environment.apps._shared.world_contract.world_contract.mailfmt import (
    DEFAULT_MAILBOX,
    Mbox,
    header_text,
    mailbox_path,
)

RESOLVED_RECIPIENTS_KEY = "resolved_recipients"


def _mail_server_env() -> dict:
    """The env the task's mcp config gives the mail server; the lazy import avoids a coordinator/gateway cycle."""
    try:
        from ..gateway.state import get_mcp_config

        config = get_mcp_config()
        for name, server in (getattr(config, "mcpServers", None) or {}).items():
            if "mail" in str(name):
                return dict(getattr(server, "env", None) or {})
    except Exception:
        pass
    return {}


def _mail_root() -> str:
    """The mail data root as the mail server resolves it; its configured env wins over the process env."""
    env = _mail_server_env()

    def get(name: str, default: str | None = None) -> str | None:
        return env.get(name) or os.getenv(name) or default

    return get("APP_MAIL_DATA_ROOT") or os.path.join(get("APP_APPS_DATA_ROOT", "/.apps_data") or "/.apps_data", "mail")


def _mbox_path() -> str:
    """The mailbox the mail server reads: the shared rule within the data root, else the configured filename."""
    env = _mail_server_env()
    filename = env.get("APP_MAIL_MBOX_FILENAME") or os.getenv("APP_MAIL_MBOX_FILENAME", DEFAULT_MAILBOX)
    return mailbox_path(_mail_root(), filename or DEFAULT_MAILBOX)


def _caller_email(caller_actor_id: object) -> str | None:
    """The calling actor's own address (bare, lowercased) from identities.json, or None; mirrors the server's caller_email."""
    if not isinstance(caller_actor_id, str) or not caller_actor_id:
        return None
    try:
        with open(os.path.join(_mail_root(), "identities.json"), encoding="utf-8") as f:
            identities = json.load(f)
        ident = identities.get(caller_actor_id) if isinstance(identities, dict) else None
        email = ident.get("email") if isinstance(ident, dict) else None
        return email.lower() if isinstance(email, str) and email else None
    except (OSError, ValueError):
        return None


def _inbox(caller: str | None) -> set[str] | None:
    """The caller's address plus every distribution list it is on (directory.json), or None with no caller."""
    if caller is None:
        return None
    try:
        with open(os.path.join(_mail_root(), "directory.json"), encoding="utf-8") as f:
            lists = json.load(f).get("lists") or {}
    except (OSError, ValueError, AttributeError):
        lists = {}
    return {caller} | {a.lower() for a, members in lists.items() if isinstance(members, list) and caller in members}


def _addresses(*headers: object) -> list[str]:
    """Bare, lowercased, deduped addresses out of header-ish values (str or list of str).

    Empty values are left out: `getaddresses` gives up on the whole list when one field is empty."""
    fields: list[str] = []
    for h in headers:
        if isinstance(h, str):
            fields.append(h)
        elif isinstance(h, list):
            fields.extend(str(x) for x in h)
    fields = [f for f in fields if f.strip()]
    out: list[str] = []
    for _, addr in getaddresses(fields):
        a = addr.strip().lower()
        if a and a not in out:
            out.append(a)
    return out


_EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)


def _sent_at(msg) -> datetime:
    """The message's Date as an aware datetime; an absent or unparseable one sorts oldest."""
    try:
        parsed = parsedate_to_datetime(header_text(msg, "Date"))
    except (TypeError, ValueError):
        return _EPOCH_UTC
    if parsed is None:
        return _EPOCH_UTC
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _selector(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _bare_mail_id(mail_id: str | None) -> str:
    return (mail_id or "").strip().strip("<>").strip()


def _reply_target_headers(
    original_mail_id: str | None, thread_id: str | None, inbox: set[str] | None = None
) -> tuple[str, str, str] | None:
    """(From, To, Cc) of the replied-to message: that Message-ID, or the thread's newest the caller may read.

    `inbox` is the caller's addresses; None reads all. Thread-root and visibility rules match the mail server's."""
    path = _mbox_path()
    if not os.path.exists(path):
        return None
    box = Mbox(path)
    newest: tuple[datetime, tuple[str, str, str]] | None = None
    try:
        for msg in box:
            if original_mail_id is not None:
                hit = bool(original_mail_id) and _bare_mail_id(header_text(msg, "Message-ID")) == original_mail_id
            else:
                hit = (
                    bool(thread_id)
                    and _bare_mail_id(header_text(msg, "X-Thread-ID") or header_text(msg, "Message-ID")) == thread_id
                )
            if not hit:
                continue
            if (
                thread_id is not None
                and inbox is not None
                and inbox.isdisjoint(
                    # header_text, not msg.get: msg.get returns a Header for a raw UTF-8 name, which _addresses drops.
                    _addresses(*(header_text(msg, h) for h in ("To", "Cc", "Bcc", "From")))
                )
            ):
                continue  # the caller may not read it, so the app skips it too
            sent_at = _sent_at(msg)
            if newest is None or sent_at >= newest[0]:
                newest = (
                    sent_at,
                    (header_text(msg, "From"), header_text(msg, "To"), header_text(msg, "Cc")),
                )
    finally:
        box.close()
    return newest[1] if newest else None


def resolve_recipients(tool_name: str, arguments: dict, caller_actor_id: str | None) -> list[str] | None:
    """The delivery set of a mail write call by `caller_actor_id`, or None if not resolvable (→ no stamp)."""
    if tool_name not in MAIL_DELIVERY_TOOLS:
        return None
    try:
        inp = arguments.get("input")
        if isinstance(inp, str):
            inp = json.loads(inp)
        if not isinstance(inp, dict):
            return None
        # The server refuses a reply or forward whose caller it cannot resolve, so such a call has no recipients.
        caller = _caller_email(caller_actor_id)
        if tool_name == "mail_server_send_mail":
            recipients = _addresses(inp.get("to_email"), inp.get("cc"), inp.get("bcc"))
            return recipients or None
        if caller is None:
            return None
        if tool_name == "mail_server_forward_mail":
            recipients = _addresses(inp.get("to_email"), inp.get("cc"), inp.get("bcc"))
            return recipients or None
        original_id = _selector(inp.get("original_mail_id"))
        thread_id = _selector(inp.get("thread_id"))
        if (original_id is None) == (thread_id is None):
            return None
        original_id = _bare_mail_id(original_id) if original_id is not None else None
        thread_id = _bare_mail_id(thread_id) if thread_id is not None else None
        headers = _reply_target_headers(original_id, thread_id, _inbox(caller))
        if headers is None:
            return None
        from_h, to_h, cc_h = headers
        from_addrs = _addresses(from_h)
        if tool_name == "mail_server_reply_mail":
            if from_addrs and from_addrs[0] == caller:
                # a reply to one's own mail goes to every original To except oneself
                recipients = [a for a in _addresses(to_h) if a != caller] or from_addrs
            else:
                recipients = from_addrs
        else:  # reply_all: every original party except the one replying (never self-wake)
            recipients = [a for a in _addresses(from_h, to_h, cc_h) if a != caller] or from_addrs
        return recipients or None
    except Exception:
        return None


def delivered_recipients(structured_content: object) -> list[str] | None:
    """Who a mail write that took effect went to, per the app's answer (`data.recipients`); None when it names no one."""
    try:
        data = structured_content.get("data") if isinstance(structured_content, dict) else None
        sent = data.get("recipients") if isinstance(data, dict) else None
        if not isinstance(sent, list):
            return None
        return _addresses([a for a in sent if isinstance(a, str)]) or None
    except Exception:
        return None


def stored_mail(mail_id: str | None) -> dict | None:
    """The stored copy of a mail by Message-ID: {"subject", "body", "attachments"}, or None if unreadable.

    A wake item is built from this, not from the call's arguments: a reply or forward names no subject,
    and a forward's attachments are in the stored mail only."""
    wanted = _bare_mail_id(mail_id)
    if not wanted:
        return None
    try:
        path = _mbox_path()
        if not os.path.exists(path):
            return None
        box = Mbox(path)  # a non-ASCII `From ` line must not hide the mail (mailfmt)
        try:
            for msg in box:
                if _bare_mail_id(header_text(msg, "Message-ID")) == wanted:
                    return _readable(msg)
        finally:
            box.close()
    except Exception:
        return None
    return None


def _readable(msg) -> dict:
    """Subject, body text and attachment names of a stored message."""
    from email.header import decode_header, make_header

    subject = str(make_header(decode_header(str(msg.get("Subject") or ""))))
    body, names = "", []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = part.get_filename()
        if name:
            names.append(str(make_header(decode_header(name))))
        elif not body and part.get_content_maintype() == "text":
            payload = part.get_payload(decode=True) or b""
            body = payload.decode(part.get_content_charset() or "utf-8", "replace")
    return {"subject": subject, "body": body.rstrip("\n"), "attachments": names}
