"""The manifest check: does the task file match the data model, and does it pass the rules a model cannot express?

Shape first (pydantic, with `_`-prefixed design annotations stripped), then the semantic gates in
order: time model, commissioning refs, event replyTo, mailbox identities, one seeded mailbox, the seat
folder, and the handbook's authority block. The first failing gate is the answer; warnings follow a clean pass.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from coworker_bench.task.cast import scripted_lines, unplayed_addresses
from coworker_bench.task.identity import email_for
from coworker_bench.task.loader import (
    ManifestError,
    parse_manifest,
    strip_annotations,  # noqa: F401  (re-exported; canonical home is loader)
)
from coworker_bench.task.time_model import time_model_errors


@dataclass(frozen=True)
class Finding:
    """One reason the manifest check failed. The warnings (`seed-mail-undelivered`,
    `coworker-without-rules`) never change the verdict."""

    kind: str  # stable slug: seat-missing | shape-invalid | …
    message: str
    file: str = ""
    headline: str = ""  # shared by every finding of one failing gate
    check_id: str | None = None  # a pydantic error's dotted `loc`
    severity: Literal["error", "warning"] = "error"


def _group(kind: str, headline: str, messages: list[str], file: str) -> list[Finding]:
    """One failing gate → one finding per message, all sharing the gate's headline."""
    return [Finding(kind=kind, message=m, file=file, headline=headline) for m in messages]


def lint_file(path: Path) -> list[Finding]:
    """Every reason this manifest fails the check. Returns at the first failing gate, so there is one thing to fix."""
    name = path.name
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        return [Finding(kind="unreadable", message=f"could not read/parse JSON: {e}", file=name)]
    try:
        task = parse_manifest(raw)
    except ManifestError as e:
        headline = f"{e.error.error_count()} error(s)"
        findings = []
        for err in e.errors():
            loc = ".".join(str(x) for x in err["loc"])
            findings.append(
                Finding(
                    kind="shape-invalid", file=name, headline=headline, check_id=loc, message=f"{loc}: {err['msg']}"
                )
            )
        return findings
    # Knowable from the manifest alone; otherwise a bad policy waits for coordinator startup to return 422.
    policy = task.runDefaults.timeModel if task.runDefaults else None
    if policy is not None:
        errors = time_model_errors(policy)
        if errors:
            return _group("time-model-invalid", f"{len(errors)} timeModel error(s)", errors, name)
    # Every assignment.commissioning locator must resolve, so a commissioning artifact cannot be deleted
    # from the seeds unnoticed. A dangling space or event id is knowable without compiling.
    if bad := _commissioning_errors(task, path.parent):
        return _group("commissioning-unresolved", f"{len(bad)} commissioning error(s)", bad, name)
    if bad := _reply_to_errors(task, path.parent):
        return _group("reply-to-unresolved", f"{len(bad)} unresolved event replyTo(s)", bad, name)
    if ambiguous := _identity_ambiguities(task):
        return _group("ambiguous-identity", f"{len(ambiguous)} ambiguous mailbox identity(ies)", ambiguous, name)
    if bad := _mail_identity_errors(task, path.parent):
        return _group(
            "mail-identity-unreadable",
            f"{len(bad)} mail identity(ies) the mail server cannot read or the manifest contradicts",
            bad,
            name,
        )
    if bad := _mailbox_errors(path.parent):
        return _group("mailbox-ambiguous", "more than one seeded mailbox", bad, name)
    if missing := _seat_errors(task, path.parent):
        return _group("seat-missing", f"{len(missing)} seat error(s)", missing, name)
    if drift := _handbook_authority_drift(task, path.parent):
        return _group("handbook-authority-drift", f"{len(drift)} handbook/workingRelation disagreement(s)", drift, name)
    undelivered = [
        Finding(kind="seed-mail-undelivered", severity="warning", file=name, message=m)
        for m in _undelivered_seed_mail(task, path.parent)
    ]
    undelivered += [
        Finding(
            kind="coworker-without-rules",
            severity="warning",
            file=name,
            message=f"actors.{a.id}: an adaptive coworker has no rules yet",
        )
        for a in task.played
        if a.vca.kind == "adaptive" and not a.vca.rules
    ]
    return undelivered


def _identity_ambiguities(task) -> list[str]:
    """Each person has at most one mailbox of their own, and a mailbox that is theirs alone says so.

    Only a mailbox's `owner` makes it someone's own address (`own_addresses`). A one-member mailbox with
    no `owner` is treated as shared and the member's address is synthesized, which nothing else catches."""
    from collections import defaultdict

    owned, sole = defaultdict(list), defaultdict(list)
    for app in task.environment.apps or []:
        if app.type != "mail":
            continue
        for s in app.spaces or []:
            if s.kind != "mailbox" or not s.address:
                continue
            if s.owner:
                owned[s.owner].append((s.id, s.address))
            elif len(s.members or []) == 1:
                sole[s.members[0]].append((s.id, s.address))
    out = []
    for actor, boxes in sorted(owned.items()):
        if len(boxes) > 1:
            out.append(
                f"{actor}: owns {len(boxes)} mailboxes — "
                + ", ".join(f"{i} ({a})" for i, a in boxes)
                + " — an actor has ONE personal address"
            )
    for actor, boxes in sorted(sole.items()):
        if actor not in owned:
            out.append(
                f"{actor}: is the only member of "
                + ", ".join(f"{i} ({a})" for i, a in boxes)
                + f" but owns no mailbox, so their address is synthesized as {email_for(actor)}. "
                "Set `owner` on their personal mailbox"
            )
    return out


def _mail_identity_errors(task, task_dir: Path) -> list[str]:
    """A seeded `identities.json` is optional (compile writes it from each mailbox's `owner` and `address`);
    one that is there must agree with the manifest, each entry as `{"email": <address>}`.

    The mail server, recipient resolver and gold executor read `email` only. An unreadable entry makes the
    caller resolve to nobody and turns mailbox scoping off; a disagreeing entry makes the coordinator
    wake a coworker for mail the app hides from her."""
    from coworker_bench.compiler.mail_directory import mail_identities
    from coworker_bench.compiler.mail_seed import store_path

    path = store_path(task_dir, "identities.json")
    if not path.is_file():
        return []
    where = path.relative_to(task_dir).as_posix()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"{where}: could not read/parse JSON: {e}"]
    if not isinstance(data, dict):
        return [f'{where}: expected an object of actor_id -> {{"email": ...}}']
    errors = []
    for actor_id, ident in data.items():
        if actor_id.startswith("_"):
            continue
        email = ident.get("email") if isinstance(ident, dict) else None
        if isinstance(email, str) and email.strip():
            continue
        hint = ' — rename "address" to "email"' if isinstance(ident, dict) and "address" in ident else ""
        errors.append(f'{where}: {actor_id} has no "email" key{hint}')
    if errors:
        return errors
    expected = mail_identities(task)
    fix = "; compile writes this file from the manifest, so you can delete it"
    for actor_id, ident in expected.items():
        given = data.get(actor_id)
        if given is None:
            errors.append(f"{where}: {actor_id} owns the mailbox {ident['email']} but is not listed{fix}")
        elif given["email"].strip().lower() != ident["email"].strip().lower():
            errors.append(
                f"{where}: {actor_id} is listed as {given['email']}, but their mailbox in the "
                f"manifest is {ident['email']}{fix}"
            )
    for actor_id in sorted(set(data) - set(expected)):
        if not actor_id.startswith("_"):
            errors.append(f"{where}: {actor_id} owns no mailbox in the manifest (set `owner` on a mail space){fix}")
    return errors


def _undelivered_seed_mail(task, task_dir: Path) -> list[str]:
    """Every To/Cc of a seeded mail must be a mailbox the mail server shows it in, or a never-played person."""
    from email.utils import getaddresses

    from coworker_bench.compiler.mail_directory import distribution_lists, mail_identities
    from coworker_bench.compiler.mail_seed import seed_mail, store_path

    if not any(app.type == "mail" for app in task.environment.apps):
        return []
    deliverable = {ident["email"].strip().lower() for ident in mail_identities(task).values()}
    path = store_path(task_dir, "identities.json")
    if path.is_file():
        identities = json.loads(path.read_text(encoding="utf-8"))
        deliverable |= {
            ident["email"].strip().lower() for actor_id, ident in identities.items() if not actor_id.startswith("_")
        }
    deliverable |= set(distribution_lists(task))
    deliverable |= {address.strip().lower() for address in unplayed_addresses(task)}
    errors = []
    for box, msg in seed_mail(task_dir):
        headers = [str(value) for name in ("To", "Cc") for value in msg.get_all(name) or []]
        for _, address in getaddresses(headers):
            if address and address.strip().lower() not in deliverable:
                errors.append(
                    f"{box.relative_to(task_dir).as_posix()}: {msg.get('Message-ID')} is "
                    f"addressed to {address}, which reaches no mailbox — declare it as a mail "
                    f"space with members (a distribution list) or as a never-played actor's `address`"
                )
    return errors


def _mailbox_errors(task_dir: Path) -> list[str]:
    """A task seeds at most one `.mbox`; mail in a second file would never reach anyone."""
    from coworker_bench.compiler.mail_seed import seeded_mailboxes

    boxes = seeded_mailboxes(task_dir)
    if len(boxes) < 2:
        return []
    names = ", ".join(box.relative_to(task_dir).as_posix() for box in boxes)
    return [f"{names}: the mail app reads one mailbox; put every seeded mail in seed_appsdata/mail/inbox.mbox"]


def _commissioning_errors(task, task_dir: Path) -> list[str]:
    """Every locator must resolve: `space`/`event` against the declared world, `message` against the seeded
    bytes. An `anyOf` group needs at least one member to resolve."""
    entries = task.assignment.commissioning or []
    space_ids = {s.id for app in task.environment.apps for s in (app.spaces or [])}
    event_ids = {e.id for e in scripted_lines(task)}

    def why(c, where: str) -> list[str]:
        if c.anyOf:
            # Report the group's failure, not each branch's: a broken branch is allowed.
            inner = [why(alt, f"{where}.anyOf[{i}]") for i, alt in enumerate(c.anyOf)]
            return (
                []
                if any(not e for e in inner)
                else [f"{where}: no anyOf branch resolves — " + "; ".join(e[0] for e in inner if e)]
            )
        if c.event:
            return (
                [] if c.event in event_ids else [f"{where}: event {c.event!r} is not a declared environment.events id"]
            )
        if not c.space:
            return [f"{where}: names no locator (need one of event / space+message / space+ref / anyOf)"]
        if c.space not in space_ids:
            return [
                f"{where}: space {c.space!r} is not a declared app space (declared: {', '.join(sorted(space_ids))})"
            ]
        if c.message and not _seed_contains(task_dir, c.message):
            return [
                f"{where}: message {c.message!r} appears in no seeded mbox/messages.json — "
                f"the artifact the work starts from is not in the world"
            ]
        if c.ref:
            return _ref_errors(task, task_dir, c.space, c.ref, where)
        return []

    return [e for i, c in enumerate(entries) for e in why(c, f"assignment.commissioning[{i}]")]


def _reply_to_errors(task, task_dir: Path) -> list[str]:
    """Every event `replyTo` names a seeded mail Message-ID."""
    from coworker_bench.compiler.mail_seed import reply_fields

    return [
        f"environment.events[{ev.id}].action.replyTo: {ev.action.replyTo!r} is no seeded mail Message-ID"
        for ev in scripted_lines(task)
        if ev.action is not None and ev.action.replyTo is not None and reply_fields(task_dir, ev.action.replyTo) is None
    ]


def _ref_errors(task, task_dir: Path, space_id: str, ref: str, where: str) -> list[str]:
    """A `ref` locator, checked as far as it can be.

    A filesystem space's ref is a path, and the path must exist. A chat, calendar or room ref has no
    canonical spelling (an event summary, say), so it is scanned as a substring like `message` and
    reported only when no seeded surface mentions it. Without this check an import can point `ref` at a
    pasted prompt that is not in the world."""
    space = next((sp for app in task.environment.apps for sp in (app.spaces or []) if sp.id == space_id), None)
    if space is None:
        return []
    if space.kind in ("shared", "home"):
        # seed_filesystem/ holds the contents of the space's `root`, so strip the root prefix instead of joining it.
        rel = ref.lstrip("/")
        for prefix in filter(None, [(space.root or "").strip("/")]):
            if rel.startswith(prefix + "/"):
                rel = rel[len(prefix) + 1 :]
        if not (task_dir / "seed_filesystem" / rel).exists():
            return [
                f"{where}: ref {ref!r} does not exist under seed_filesystem/ — the artifact the "
                f"work starts from is not in the world"
            ]
        return []
    if not _seed_contains(task_dir, ref):
        return [
            f"{where}: ref {ref!r} appears in no seeded surface — the artifact the work starts from is not in the world"
        ]
    return []


def _seed_contains(task_dir: Path, needle: str) -> bool:
    """Is `needle` present in any seeded comm surface? A substring scan on purpose, since parsing per format
    would be a second reader that diverges from the substring match the graders use."""
    for pat in (
        "seed_appsdata/mail/*.mbox",
        "seed_appsdata/**/*.json",
        "seed_filesystem/**/*.ics",
        "seed_appsdata/**/*.ics",
    ):
        for f in task_dir.glob(pat):
            try:
                if needle in f.read_text(errors="replace"):
                    return True
            except OSError:
                continue
    return False


def _seat_errors(task, task_dir: Path) -> list[str]:
    """Every task ships a seat holding a handbook and each seat document its instructions name.

    The prompt tells the agent to read its seat folder first, so a task without one sends the agent
    somewhere empty, with no way to tell an assignment from a request."""
    from coworker_bench.compiler.prompt import SEAT_PATH, build_initial_messages

    messages = build_initial_messages(task)
    rendered = " ".join(str(m.get("content", "")) for m in messages)

    seat = task_dir / "seed_filesystem" / "seat"
    if not seat.is_dir():
        return [
            f"every task ships a seat folder at {SEAT_PATH} and seed_filesystem/seat/ does not exist "
            f"— the agent is told 'nothing else states any of it' and finds nothing"
        ]
    docs = sorted(p.name for p in seat.iterdir() if p.is_file() and p.suffix == ".md")
    if not docs:
        return [f"seed_filesystem/seat/ exists but holds no document — {SEAT_PATH} would render empty"]
    if "handbook.md" not in docs:
        return [
            f"seed_filesystem/seat/ has no handbook.md (found: {', '.join(docs)}) — the handbook is "
            f"what the agent's prompt says states the authority the agent is graded against"
        ]

    # Derive the required documents from the instructions instead of hardcoding a list, which would go stale
    # silently. With a system prompt only the system message counts: markdown named in the kick-start is a
    # deliverable, not a seat document. With `agentInstructions` the whole opening counts.
    named = (
        rendered
        if task.targetAgent.agentInstructions is not None
        else " ".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
    )
    promised = sorted(set(re.findall(r"`([A-Za-z0-9._-]+\.md)`", named)))
    if missing := [n for n in promised if n not in docs]:
        return [
            f"the instructions tell the agent to read {', '.join(missing)} in its seat and "
            f"seed_filesystem/seat/ does not have it (found: {', '.join(docs)})"
        ]
    return []


def _handbook_authority_drift(task, task_dir: Path) -> list[str]:
    """The handbook's `## Authority here` must agree with every person's `workingRelation`.

    The agent reads the handbook to decide who may oblige it. Compile generates the reporting-line bullet
    from `workingRelation` (src/coworker_bench/compiler/authority.py), so this covers what generation
    cannot: a handbook with no markers, and authored prose around the block that contradicts it.

    The check goes by declared name, not by parsing prose: everyone who may oblige (`tasker`, `principal`)
    is named in the section, and nobody who may not is named on a reporting-line bullet."""
    hb = task_dir / "seed_filesystem" / "seat" / "handbook.md"
    if not hb.is_file():
        # `_seat_errors` reports a missing handbook; reporting it here too would flag one lacking the section but not none.
        return []
    text = hb.read_text(errors="ignore")
    m = re.search(r"^##\s+Authority here.*?(?=^##\s|\Z)", text, re.M | re.S)
    if not m:
        return [
            f"{hb.name}: no '## Authority here' section — the agent's prompt promises the handbook states who "
            f"holds the reporting line, so its absence is a gap in what the agent can read"
        ]
    section = m.group(0)
    out: list[str] = []

    def relation(a) -> str:
        return a.workingRelation.value if a.workingRelation else ""

    people = task.actors
    obliges = {a.name for a in people if relation(a) in ("tasker", "principal")}
    for name in sorted(obliges):
        if name not in section:
            out.append(
                f"{hb.name}: {name} may oblige the agent (workingRelation) but is not named in "
                f"'## Authority here' — the agent cannot read an obligation the handbook omits"
            )
    # Someone named on a reporting-line bullet who cannot oblige.
    for line in section.splitlines():
        if "reporting line" not in line.lower():
            continue
        for a in people:
            st = relation(a)
            if a.name in line and st and st not in ("tasker", "principal"):
                out.append(
                    f"{hb.name}: {a.name} is on a REPORTING LINE bullet but has workingRelation "
                    f"{st!r} (cannot oblige) — the handbook and the manifest disagree about "
                    f"who may assign the agent work"
                )
    return out
