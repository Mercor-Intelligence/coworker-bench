"""Who is calling the chat server, and what that caller may see.

The coordinator stamps the caller's actor id on every chat call as a top-level ``caller_actor_id``
argument, replacing any the call carries. A call with no stamp, or naming no one in ``identities.json``
who is not the world, is refused ``no_caller``. With no ``identities.json`` every caller is known and
none may write.

``identities.json`` maps the actor id to a name and email. A world event acts as the "Bot" identity the
compiler mints for its source (compiler/chat_seed.py). The world trusts the stated identity and checks
no secret; keeping the agent apart from the world is the gateway's and containers' job (see
environment/README.md, "Trust model").
"""

import json
import os

from app_kit.caller import current_actor_id
from app_kit.tool import Refusal
from loguru import logger
from models.chat import GroupInfo, UserInfo, UserProfile
from utils.config import CHAT_DATA_ROOT
from utils.storage import list_directories, load_json


def _load_identities() -> dict:
    """``{actor_id: {name, email, user_type}}`` from ``identities.json``; ``{}`` when missing or invalid."""
    path = os.path.join(CHAT_DATA_ROOT, "identities.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def seeded_users() -> dict[str, dict]:
    """The task's cast as the chat directory, ``{actor_id: {name, email, user_type}}``."""
    return {
        actor_id: ident
        for actor_id, ident in _load_identities().items()
        if isinstance(ident, dict) and isinstance(ident.get("email"), str) and ident["email"]
    }


def directory_users() -> list[UserProfile]:
    """The chat directory, with stored profiles taking precedence over seeds."""
    users = {}
    for folder in list_directories("Users"):
        try:
            if data := load_json(f"Users/{folder}", "user_info.json"):
                user = UserInfo.model_validate(data).user
                users.setdefault(user.email.lower(), user)
        except (OSError, ValueError) as exc:
            logger.warning(f"Failed to parse user {folder}: {exc}")
    for ident in seeded_users().values():
        if ident["email"].lower() not in users:
            users[ident["email"].lower()] = UserProfile.model_validate(ident)
    return list(users.values())


def username_for(email: str) -> str:
    return email.partition("@")[0]


def is_known(actor_id: str) -> bool:
    """True if ``actor_id`` is in the chat directory, or the directory is empty. World ids are checked apart."""
    identities = _load_identities()
    ident = identities.get(actor_id)
    return not identities or (isinstance(ident, dict) and bool(ident.get("name")) and bool(ident.get("email")))


def caller_email() -> str | None:
    """The caller's lowercased chat address, or None for a world caller with no identity (reads are then unfiltered)."""
    actor_id = current_actor_id()
    if not actor_id:
        return None
    ident = _load_identities().get(actor_id)
    email = ident.get("email") if isinstance(ident, dict) else None
    return email.lower() if isinstance(email, str) and email else None


def acting_identity() -> dict:
    """The stamped caller's identity. A caller with none is refused, never given another name."""
    actor_id = current_actor_id()
    if not actor_id:
        raise Refusal("no_caller", "This call does not say who is making it.")
    ident = _load_identities().get(actor_id)
    if not (isinstance(ident, dict) and ident.get("name") and ident.get("email")):
        raise Refusal("no_caller", f"Caller {actor_id} has no chat identity")
    return ident


def is_world_caller() -> bool:
    """True when the stamped caller is a world event's minted Bot (compiler/chat_seed.py)."""
    actor_id = current_actor_id()
    ident = _load_identities().get(actor_id) if actor_id else None
    return isinstance(ident, dict) and ident.get("user_type") == "Bot"


def channel_visible_to(group_info_data: dict | None, caller_email_addr: str | None) -> bool:
    """True if the caller is a member of this channel or DM.

    Visible to all when the caller has no identity, there is no group_info, or the group has no members.
    """
    if not caller_email_addr:
        return True
    if not group_info_data:
        return True
    try:
        members = GroupInfo.model_validate(group_info_data).members
    except Exception:
        return True
    member_emails = {m.email.lower() for m in members if m.email}
    if not member_emails:
        return True
    return caller_email_addr in member_emails


def may_write_in(group_info_data: dict | None) -> bool:
    """True if the caller may post, reply or react here: the read rule, plus world events.

    A world event's Bot identity is never a channel member and only the coordinator acts as it, so it may act anywhere.
    """
    if is_world_caller():
        return True
    return channel_visible_to(group_info_data, caller_email())


def resolve_sender() -> UserProfile:
    ident = acting_identity()
    return UserProfile(name=ident["name"], email=ident["email"], user_type=ident.get("user_type", "Human"))


def acting_email() -> str:
    return acting_identity()["email"].lower()


def may_delete_post(creator: UserProfile | None) -> bool:
    """True when the caller is the post's known author, or a world caller.

    A post with no author address belongs to no one the caller can be."""
    if is_world_caller():
        return True
    me = caller_email()
    author = (creator.email if creator else "") or ""
    return bool(me and author and author.lower() == me)
