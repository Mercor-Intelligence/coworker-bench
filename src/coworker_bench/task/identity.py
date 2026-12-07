"""Resolve actor ids → identity (display name + email): the one source chat_seed, the mail identities and the
coordinator's deliveries config all read.

Display names come from `actors[].name` / `targetAgent.name`; an actor's address is the `address` of the mail
space they own (see `own_addresses`), or their declared address. A mailbox with no owner is shared and belongs
to no one. A coworker with neither address gets one based on their name.

"You" is a perspective, not a name: it may be rendered when viewer == subject but is never stored as an
identity, since stored names must read correctly from every seat.
"""

from __future__ import annotations

import re
import unicodedata

DEFAULT_DOMAIN = "corp.test"
TA_ID = "target_agent"
COORDINATOR_ID = "coordinator"
# Must match src/coworker_bench/environment/coordinator/tool_audience.py::COORDINATOR_ID_PREFIX.
COORDINATOR_PREFIX = f"{COORDINATOR_ID}__"
DEFAULT_TA_NAME = "Isaac Jobinson"  # the unnamed target agent's in-world name (the house default)


def is_coordinator(actor_id: str) -> bool:
    return actor_id == COORDINATOR_ID or actor_id.startswith(COORDINATOR_PREFIX)


def _slug(source: str) -> str:
    out = "".join(c if c.isalnum() else " " for c in source.lower()).split()
    return "_".join(out)[:48].strip("_") or "source"


def event_chat_senders(events, keep_bare: bool = True) -> dict[str, str]:
    """Event source -> chat actor id. With `keep_bare`, the last declared source keeps the bare COORDINATOR_ID."""
    if not events:
        return {}
    out: dict[str, str] = {events[-1].source: COORDINATOR_ID} if keep_bare else {}
    for event in events:
        if not event.acts_in_chat or event.source in out:
            continue
        base = COORDINATOR_PREFIX + _slug(event.source)
        actor_id, n = base, 1
        while actor_id in out.values():
            n += 1
            actor_id = f"{base}_{n}"
        out[event.source] = actor_id
    return out


def event_actor_id(event, senders: dict[str, str]) -> str:
    """The actor an event's action runs as: its `attributed_to` coworker, else the event's sender.

    Every chat act of a world event (post, reaction, rename, delete) runs as the source's minted
    Bot, so the chat app records it as the world's. The bare coordinator has no chat identity."""
    if event.attributed_to:
        return event.attributed_to
    return senders.get(event.source, COORDINATOR_ID) if event.acts_in_chat else COORDINATOR_ID


def _get(o, key: str):
    # the compile path holds the typed Task; authoring tools may hold raw manifest dicts — same resolver
    return o.get(key) if isinstance(o, dict) else getattr(o, key, None)


def synthesized_address(name: str, separator: str, used_usernames: set[str]) -> str:
    """Allocate a public address whose username does not clash with an existing address."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    base = separator.join(re.findall(r"[a-z0-9]+", ascii_name.lower()))[:48].rstrip(separator) or "account"
    username, n = base, 1
    while username in used_usernames:
        n += 1
        username = f"{base}{separator}{n}"
    used_usernames.add(username)
    return f"{username}@{DEFAULT_DOMAIN}"


def display_for(task, actor_id: str) -> str:
    if actor_id == TA_ID:
        return (_get(_get(task, "targetAgent"), "name") or "").strip() or DEFAULT_TA_NAME
    for a in _get(task, "actors") or []:
        if _get(a, "id") == actor_id:
            return _get(a, "name")
    return actor_id


def own_addresses(task) -> dict[str, str]:
    """actor id → the address of the mailbox that is THEIR OWN: each mail space's `owner`.

    A mailbox without an `owner` is a shared address (dist list or shared inbox), even with one
    member. Actors absent here have no mailbox of their own."""
    return {
        _get(s, "owner"): _get(s, "address")
        for app in (_get(_get(task, "environment"), "apps") or [])
        if _get(app, "type") == "mail"
        for s in (_get(app, "spaces") or [])
        if _get(s, "kind") == "mailbox" and _get(s, "address") and _get(s, "owner")
    }


def declared_addresses(task) -> set[str]:
    """All authored mailbox and person addresses, including people who are not played."""
    spaces = {
        address.strip().lower()
        for app in _get(_get(task, "environment"), "apps") or []
        if _get(app, "type") == "mail"
        for space in _get(app, "spaces") or []
        if (address := _get(space, "address"))
    }
    return spaces | {
        address.strip().lower() for actor in _get(task, "actors") or [] if (address := _get(actor, "address"))
    }


def actor_addresses(task, own: dict[str, str] | None = None) -> dict[str, str]:
    """Resolve the cast together so two synthesized identities cannot share a username."""
    actors = _get(task, "actors") or []
    own = own_addresses(task) if own is None else own
    addresses = {TA_ID: f"{TA_ID}@{DEFAULT_DOMAIN}"}
    addresses.update({_get(a, "id"): _get(a, "address") for a in actors if _get(a, "address")})
    addresses.update(own)
    used = {address.partition("@")[0].lower() for address in declared_addresses(task) | set(addresses.values())}
    for actor in actors:
        actor_id = _get(actor, "id")
        if actor_id not in addresses and _get(actor, "vca") is not None:
            addresses[actor_id] = synthesized_address(_get(actor, "name"), ".", used)
    return addresses


def address_for(task, actor_id: str, own: dict[str, str] | None = None) -> str:
    return actor_addresses(task, own).get(actor_id, f"{actor_id}@{DEFAULT_DOMAIN}")


def declared_mail_addresses(task) -> set[str]:
    """Lowercased addresses the manifest declares: every mail space plus every offstage person."""
    spaces = {
        space.address.strip().lower()
        for app in task.environment.apps
        if app.type == "mail"
        for space in (app.spaces or [])
        if space.address
    }
    from coworker_bench.task.cast import unplayed_addresses

    return spaces | {address.strip().lower() for address in unplayed_addresses(task)}
