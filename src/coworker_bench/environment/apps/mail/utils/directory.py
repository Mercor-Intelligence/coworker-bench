"""The addresses a mail may deliver to in this world; ``tools/send_mail._deliver`` bounces the rest."""

import json
import os

from utils.config import MAIL_DATA_ROOT
from utils.identity import _load_identities, bcc_visible_to, caller_email, caller_has_no_mailbox, message_visible_to
from utils.mbox_utils import UTF8Mbox, parse_email_list, safe_get_header
from utils.path import get_mbox_path

# Written by src/coworker_bench/compiler/mail_directory.py.
DIRECTORY_FILENAME = "directory.json"
LIVE_HEADER = "X-Sent-Live"
BOUNCE_LOCAL_PART = "mailer-daemon"


def _directory() -> dict:
    try:
        with open(os.path.join(MAIL_DATA_ROOT, DIRECTORY_FILENAME), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _declared() -> set[str]:
    addresses = [ident.get("email") for ident in _load_identities().values() if isinstance(ident, dict)]
    listed = _directory().get("addresses")
    addresses += listed if isinstance(listed, list) else []
    return {a.strip().lower() for a in addresses if isinstance(a, str) and a.strip()}


def inbox_addresses() -> set[str] | None:
    """The caller's address plus every distribution list it is on; ``None`` when unresolved, empty with no mailbox."""
    if caller_has_no_mailbox():
        return set()
    me = caller_email()
    if me is None:
        return None
    lists = _directory().get("lists") or {}
    return {me} | {address for address, members in lists.items() if me in members}


def _correspondents(inbox: set[str] | None) -> set[str]:
    """Senders of stored mail plus recipients of seeded mail, from mail `inbox` may read only.

    Unreadable mail must not decide whether a send bounces, or it would reveal who appears in that mail."""
    path = get_mbox_path()
    if not os.path.exists(path):
        return set()
    found: set[str] = set()
    box = UTF8Mbox(path)
    try:
        for message in box:
            if not message_visible_to(message, inbox):
                continue
            headers = ("From",) if message.get(LIVE_HEADER) else ("From", "To", "Cc", "Bcc")
            for header in headers:
                addresses = parse_email_list(safe_get_header(message, header))
                if header == "Bcc":
                    addresses = bcc_visible_to(message, addresses, inbox) or []
                found.update(a.strip().lower() for a in addresses)
    finally:
        box.close()
    return {a for a in found if a and not a.startswith(BOUNCE_LOCAL_PART + "@")}


def known_addresses() -> set[str] | None:
    """Addresses the caller may deliver to; ``None`` when the world declares none."""
    declared = _declared()
    return declared | _correspondents(inbox_addresses()) if declared else None
