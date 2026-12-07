"""build/seed_appsdata/mail/directory.json and identities.json: the declared addresses the mail server
delivers to, and whose mailbox each caller's own is."""

from __future__ import annotations

import json
from pathlib import Path

from coworker_bench.task.identity import (
    TA_ID,
    _get,
    address_for,
    declared_mail_addresses,
    display_for,
    own_addresses,
)

DIRECTORY_PATH = "seed_appsdata/mail/directory.json"
IDENTITIES_PATH = "seed_appsdata/mail/identities.json"


def write_mail_directory(task, build_dir: Path) -> None:
    """Written only for a world with a mail app, so any other world compiles byte-identically."""
    if not any(app.type == "mail" for app in task.environment.apps):
        return
    path = Path(build_dir) / DIRECTORY_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    directory: dict = {"addresses": sorted(declared_mail_addresses(task))}
    if lists := distribution_lists(task):
        directory["lists"] = lists
    path.write_text(json.dumps(directory, indent=2) + "\n", encoding="utf-8")
    (Path(build_dir) / IDENTITIES_PATH).write_text(json.dumps(mail_identities(task), indent=2) + "\n", encoding="utf-8")


def mail_identities(task) -> dict[str, dict[str, str]]:
    """actor id → {"name", "email"} for everyone who owns or shares a mailbox; the mail app, coordinator wakes and
    triggers all read it. A shared-mailbox member without their own mailbox is listed under the shared address
    (`address_for`), else the mail app hides the shared mail they are woken for."""
    own = own_addresses(task)
    members = {
        m
        for app in _get(_get(task, "environment"), "apps") or []
        if _get(app, "type") == "mail"
        for space in _get(app, "spaces") or []
        if _get(space, "kind") == "mailbox" and _get(space, "address")
        for m in _get(space, "members") or []
    }
    people = set(own) | members
    order = [TA_ID, *(_get(a, "id") for a in _get(task, "actors") or [])]
    order += sorted(people - set(order))
    return {
        actor_id: {"name": display_for(task, actor_id), "email": address_for(task, actor_id, own)}
        for actor_id in order
        if actor_id in people
    }


def distribution_lists(task) -> dict[str, list[str]]:
    """Shared mailbox address → its members' own addresses, lowercased. Takes the typed Task or the
    raw manifest dict (the grader holds the dict)."""
    own = own_addresses(task)
    lists: dict[str, list[str]] = {}
    for app in _get(_get(task, "environment"), "apps") or []:
        if _get(app, "type") != "mail":
            continue
        for space in _get(app, "spaces") or []:
            if _get(space, "kind") != "mailbox" or not _get(space, "address"):
                continue
            address = _get(space, "address").strip().lower()
            members = {address_for(task, m, own).strip().lower() for m in _get(space, "members") or []} - {address}
            if members:
                lists[address] = sorted(members)
    return lists
