"""Per-recipient mail visibility.

All coworkers share one mbox; this module scopes reads to the caller's inbox. A message is visible
only if the caller's address, or a distribution list it is on, is in its To/Cc/Bcc/From. Only the
sender sees the whole Bcc list.

The caller is the actor id the coordinator stamps on each call (``caller_actor_id``), never a field of
the tool's input. The world trusts the stamp and does not verify it. A call with no stamp, or whose
actor ``identities.json`` does not list, is refused ``no_caller``. ``identities.json`` maps actor ids
to addresses.

The world's own ids (``coordinator``, ``coordinator__*``) have no address: they see every message,
and a scripted event may send as anyone. With no ``identities.json`` no caller resolves to an address
and every message is visible.
"""

import json
import os

from app_kit.caller import current_actor_id as stamped_actor_id
from app_kit.caller import is_world_actor
from app_kit.tool import Refusal
from utils.config import MAIL_DATA_ROOT
from utils.mbox_utils import parse_email_list, safe_get_header


def _load_identities() -> dict:
    """``{actor_id: {email: ...}}`` from ``identities.json``; ``{}`` when missing or invalid."""
    path = os.path.join(MAIL_DATA_ROOT, "identities.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def acting_actor_id() -> str | None:
    return stamped_actor_id()


def is_known(actor_id: str) -> bool:
    """True if ``identities.json`` lists ``actor_id`` with an address, or lists no one."""
    identities = _load_identities()
    ident = identities.get(actor_id)
    return not identities or (isinstance(ident, dict) and isinstance(ident.get("email"), str) and bool(ident["email"]))


def caller_email() -> str | None:
    """The caller's lowercased address, or None for the world or a world with no identities file."""
    actor_id = acting_actor_id()
    if not actor_id:
        return None
    ident = _load_identities().get(actor_id)
    email = ident.get("email") if isinstance(ident, dict) else None
    return email.lower() if isinstance(email, str) and email else None


def unresolved_caller(action: str) -> Refusal:
    """The refusal for a reply or forward whose caller has no address to send from."""
    return Refusal(
        "no_caller",
        f"Cannot {action}: your mailbox could not be identified, so there is no address to send from.",
    )


def caller_has_no_mailbox() -> bool:
    """True for a caller that ``identities.json`` does not list.

    The server refuses such a caller before any tool runs; this keeps an in-process call, without
    the middleware, from treating it as the world."""
    actor_id = acting_actor_id()
    if not actor_id or is_world_actor(actor_id):
        return False
    return bool(_load_identities()) and caller_email() is None


def _addresses(message, *headers: str) -> set[str]:
    return {addr.lower() for header in headers for addr in parse_email_list(safe_get_header(message, header)) if addr}


def message_visible_to(message, inbox: set[str] | None) -> bool:
    """True if any ``inbox`` address is a recipient or the sender of ``message``; always True for None."""
    if inbox is None:
        return True
    return not inbox.isdisjoint(_addresses(message, "To", "Cc", "Bcc", "From"))


def bcc_visible_to(message, bcc: list[str] | None, inbox: set[str] | None) -> list[str] | None:
    """The part of ``bcc`` the caller may see: all for the sender, the caller's own addresses otherwise."""
    if inbox is None or not bcc or not inbox.isdisjoint(_addresses(message, "From")):
        return bcc
    return [addr for addr in bcc if addr.lower() in inbox] or None
