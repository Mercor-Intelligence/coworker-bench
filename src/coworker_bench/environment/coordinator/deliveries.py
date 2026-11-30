"""The delivery layer: derives "something arrived for someone" from recorded mail and chat writes.

Records are separate from policy. This module turns every comm write by any actor into
`DeliveryRecord`s from the task's spaces graph (who has a mailbox, who is in which channel or dm, who
watches what) and appends them to `deliveries.jsonl`. Whether a delivery wakes its recipient is
`runtime._process_deliveries`: only deliveries caused by the target agent wake coworkers, and a
coworker's mail to a coworker lands in the records as context without spending a turn.

Directedness by space kind:
  mailbox -> the call's resolved recipients hit a member's address
  dm      -> every post is directed at the other members
  channel -> ambient unless @mentioned (resolved here against the roster) or an authored watcher

The derivation is a pure function of (config, call); resolvers return None or [] on anything
unexpected so they never break a tool call.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock

from pydantic import BaseModel, ConfigDict, Field, JsonValue, NonNegativeFloat

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import (
    CHAT_POST_TOOLS,
    MAIL_DELIVERY_TOOLS,
)
from coworker_bench.environment.coordinator.mail_recipients import stored_mail

RESOLVED_MENTIONS_KEY = "resolved_mentions"


def _outcome(call: dict | None) -> dict:
    """The recorded outcome of a call: what the app's envelope said (`summarize_tool_result`)."""
    seen = ((call or {}).get("result_summary") or {}).get("outcome")
    return seen if isinstance(seen, dict) else {}


def chat_post_landed(call: dict | None) -> bool:
    """Did this recorded chat post reach the channel? The arguments are present either way, so read the envelope's `outcome`."""
    return not (call or {}).get("error") and _outcome(call).get("ok") is True


def mail_id_of(call: dict | None) -> str | None:
    """The message id a recorded mail write committed, or None when it did not land."""
    if (call or {}).get("error"):
        return None
    seen = _outcome(call)
    return seen["id"] if seen.get("ok") is True and isinstance(seen.get("id"), str) else None


def chat_thread_of(call: dict | None) -> tuple[str, bool] | None:
    """(topic id, whether it is a thread reply) of the post a recorded chat write landed."""
    seen = _outcome(call)
    parts = seen["id"].split("/") if seen.get("ok") is True and isinstance(seen.get("id"), str) else []
    if len(parts) != 3:
        return None
    # chat_server generate_message_id: {channel}/{topic_id}/{unique}; unique == topic_id on a root.
    _, topic, unique = parts
    return topic, unique != topic


def write_landed(call: dict | None) -> bool:
    """Did this recorded comm write take effect? A mail write must also name the mail it stored."""
    if (call or {}).get("error"):
        return False
    if (call or {}).get("tool_name") in CHAT_POST_TOOLS:
        return chat_post_landed(call)
    return mail_id_of(call) is not None


def landed_write_text(calls: list[dict], actor_id: str, tool_name: str, after_sequence: int) -> str | None:
    """Result text of the landed write `actor_id` made through `tool_name` after `after_sequence`, else None.

    Only the ledger separates "rejected before the append" from "committed, result lost"; telling a
    coworker the former after the latter makes it send the mail twice."""
    for call in reversed(calls):
        if (
            call.get("sequence", 0) > after_sequence
            and call.get("actor_id") == actor_id
            and call.get("tool_name") == tool_name
            and write_landed(call)
        ):
            return str(((call.get("result_summary") or {}).get("text")) or "")
    return None


class DeliverySpace(BaseModel):
    """One container from the task's spaces model, as the coordinator needs it. Unknown keys are refused."""

    model_config = ConfigDict(extra="forbid")

    id: str
    app: str  # "mail" | "chat"
    kind: str  # mailbox | channel | dm
    members: list[str] = Field(default_factory=list)  # actor ids (incl. target_agent)
    watchers: list[str] = Field(default_factory=list)  # channel only: authored vca.watches
    address: str | None = None  # mailbox only: the space's own address; a shared mailbox has several members
    no_wake: list[str] = Field(
        default_factory=list
    )  # members who do not wake on this surface (see DeliveriesConfig.wakes_on)


class DeliveriesConfig(BaseModel):
    """The `deliveries` section of the coordinator config; absent means the layer is inert."""

    model_config = ConfigDict(extra="forbid")

    spaces: list[DeliverySpace] = Field(default_factory=list)
    emails: dict[str, str] = Field(default_factory=dict)  # actor_id → address (mail mapping)
    names: dict[str, str] = Field(default_factory=dict)  # actor_id → display name (mentions)
    directory: dict[str, str] = Field(
        default_factory=dict
    )  # address -> name of people outside the cast a coworker may write to
    wake_delay_seconds: float = 30.0  # sim-seconds between arrival and the coworker acting
    wake_timeout_seconds: int = 600
    max_reactive_wakes: int = 100  # per-coworker ceiling; exceeding it is reported, not silent
    # Per-coworker overrides.
    wake_delays: dict[str, NonNegativeFloat] = Field(default_factory=dict)
    wake_timeouts: dict[str, int] = Field(default_factory=dict)
    # Global wake opt-out (vca.wakes: false): deliveries still land as records but never schedule a wake.
    # The per-surface opt-out is DeliverySpace.no_wake; both feed wakes_on().
    no_wake: list[str] = Field(default_factory=list)
    # actor_id -> ordered (from, until) spans; a delivery landing in one wakes the coworker at its end (see wake_at).
    away_windows: dict[str, list[tuple[datetime, datetime]]] = Field(default_factory=dict)
    # True: coworkers get the verbs (reply/post/write/do_nothing) and raw mail/chat writes are hidden and rejected.
    verb_facade: bool = True

    def delay_for(self, actor_id: str) -> float:
        return self.wake_delays.get(actor_id, self.wake_delay_seconds)

    def wake_at(self, actor_id: str, now: datetime) -> datetime:
        """When a delivery arriving at `now` wakes `actor_id`: after its notice delay, or at the end of the
        away window the arrival or delay falls in, moving on past adjoining or overlapping windows."""
        due = now + timedelta(seconds=self.delay_for(actor_id))
        windows = self.away_windows.get(actor_id, [])
        wake = due
        for start, end in windows:
            if start <= now < end or start <= due < end:
                wake = end.astimezone(now.tzinfo)
                break
        else:
            return due
        moved = True
        while moved:
            moved = False
            for start, end in windows:
                if start <= wake < end:
                    wake = end.astimezone(now.tzinfo)
                    moved = True
        return wake

    def timeout_for(self, actor_id: str) -> int:
        return self.wake_timeouts.get(actor_id, self.wake_timeout_seconds)

    def chat_space(self, channel_id: str) -> DeliverySpace | None:
        for s in self.spaces:
            if s.app == "chat" and s.id == channel_id:
                return s
        return None

    def space(self, space_id: str) -> DeliverySpace | None:
        """Any space by id; use `chat_space` when the app is known, since a mail and a chat space may share an id."""
        for s in self.spaces:
            if s.id == space_id:
                return s
        return None

    def wakes_on(self, actor_id: str, space_id: str) -> bool:
        """Whether a delivery to `actor_id` in `space_id` may spend a reactive turn.

        `vca.wakes: false` is per-actor; `Space.no_wake` is per-surface. Neither suppresses the record,
        so an opted-out arrival is still context on the recipient's next turn."""
        if actor_id in self.no_wake:
            return False
        space = self.space(space_id)
        return space is None or actor_id not in space.no_wake

    def mailbox_deliverees(self) -> dict[str, list[tuple[str, str]]]:
        """address -> [(actor_id, mailbox space id)]: who a mail to that address lands in front of.

        The space's own `address` wins; a single-member space falls back to the member's `emails` entry."""
        out: dict[str, list[tuple[str, str]]] = {}
        for s in self.spaces:
            if s.app != "mail" or s.kind != "mailbox":
                continue
            addr = (s.address or "").lower()
            if not addr and len(s.members) == 1:
                addr = self.emails.get(s.members[0], "").lower()
            if not addr:
                continue
            for m in s.members:
                out.setdefault(addr, []).append((m, s.id))
        return out


class DeliveryRecord(BaseModel):
    """One directed arrival; `via` says why it counted as directed."""

    app: str  # "mail" | "chat"
    space_id: str
    sender_actor_id: str
    recipient_actor_id: str
    via: str  # recipient | dm | mention | watch
    source_call_sequence: int
    timestamp: str
    sim_time: str
    woke: bool = False  # set by the wake policy, not the derivation
    scheduled: bool = False  # this record scheduled the wake; a coalesced rider is woke=True, scheduled=False
    ceiling_exceeded: bool = False  # wake suppressed by the coworker's wake ceiling
    due_at: str | None = None  # sim-time the wake is due; a coalesced rider carries the pending wake's


def _mention_candidates(cfg: DeliveriesConfig, actor_id: str, member_ids: list[str]) -> list[str]:
    """The @-tokens that address `actor_id`: display name, first name if unique among members, email local-part."""
    out = []
    name = cfg.names.get(actor_id, "")
    if name:
        out.append(name)
        first = name.split()[0]
        firsts = [cfg.names.get(m, "").split()[0] for m in member_ids if cfg.names.get(m)]
        # Only a capitalized first token counts, so a role label like "the IB analyst" does not make "@the" a mention.
        if first[:1].isupper() and firsts.count(first) == 1:
            out.append(first)
    email = cfg.emails.get(actor_id, "")
    if "@" in email:
        out.append(email.split("@", 1)[0])
    return out


# A hyphen, dot or apostrophe followed by a letter continues the name ("@Ana-Maria", "@D'Souza"), so "@Ana"
# must not match inside it; a closing dot or dash and a possessive ("@Ana's") still end the mention.
_NAME_ENDS = r"(?!\w|[-.]\w|['’](?!s\b)\w)"


def resolve_mentions(cfg: DeliveriesConfig, tool_name: str, arguments: dict[str, JsonValue]) -> list[str] | None:
    """Actor ids @mentioned in a chat post, resolved against that space's roster only.

    `@` + display name, unique first name or email local-part, case-insensitive. An unresolvable `@`
    resolves to nothing, so it fails toward ambient and never toward a spurious wake."""
    try:
        if tool_name not in CHAT_POST_TOOLS:
            return None
        request = arguments.get("request")
        if not isinstance(request, dict):
            return None
        channel_id, text = request.get("channel_id"), request.get("message")
        if not isinstance(channel_id, str) or not isinstance(text, str) or "@" not in text:
            return None
        space = cfg.chat_space(channel_id)
        if space is None:
            return None
        mentioned = []
        for member in space.members:
            for cand in _mention_candidates(cfg, member, space.members):
                if re.search("@" + re.escape(cand) + _NAME_ENDS, text, re.IGNORECASE):
                    mentioned.append(member)
                    break
        return sorted(set(mentioned)) or None
    except Exception:
        return None  # never break the tool call


def derive_deliveries(
    cfg: DeliveriesConfig,
    *,
    tool_name: str,
    arguments: dict[str, JsonValue],
    actor_id: str,
    sequence: int,
    timestamp: str,
    sim_time: str,
) -> list[DeliveryRecord]:
    """All directed arrivals caused by one recorded call; `arguments` is the observed copy with the resolved_* stamps."""
    try:
        recipients: list[tuple[str, str, str]] = []  # (recipient_actor, space_id, via)
        if tool_name in MAIL_DELIVERY_TOOLS:
            addresses = arguments.get("resolved_recipients")
            if isinstance(addresses, list):
                by_addr = cfg.mailbox_deliverees()
                for addr in addresses:
                    for actor, space_id in by_addr.get(str(addr).lower(), []):
                        recipients.append((actor, space_id, "recipient"))
        elif tool_name in CHAT_POST_TOOLS:
            request = arguments.get("request")
            channel_id = request.get("channel_id") if isinstance(request, dict) else None
            space = cfg.chat_space(channel_id) if isinstance(channel_id, str) else None
            if space is not None:
                if space.kind == "dm":
                    recipients += [(m, space.id, "dm") for m in space.members]
                else:  # channel: directed = mentions ∪ watchers, never the ambient roster
                    mentions = arguments.get(RESOLVED_MENTIONS_KEY)
                    if isinstance(mentions, list):
                        recipients += [(str(m), space.id, "mention") for m in mentions]
                    recipients += [(w, space.id, "watch") for w in space.watchers]
        # One record per recipient, never the sender. A person reached through two spaces keeps the one
        # that wakes her, so a muted list only mutes mail that reaches her through the list alone.
        chosen: dict[str, tuple[str, str]] = {}
        for recipient, space_id, via in recipients:
            if recipient == actor_id:
                continue
            kept = chosen.get(recipient)
            if kept is None or (not cfg.wakes_on(recipient, kept[0]) and cfg.wakes_on(recipient, space_id)):
                chosen[recipient] = (space_id, via)
        return [
            DeliveryRecord(
                app="mail" if tool_name in MAIL_DELIVERY_TOOLS else "chat",
                space_id=space_id,
                sender_actor_id=actor_id,
                recipient_actor_id=recipient,
                via=via,
                source_call_sequence=sequence,
                timestamp=timestamp,
                sim_time=sim_time,
            )
            for recipient, (space_id, via) in chosen.items()
        ]
    except Exception:
        return []


class DeliveriesStore:
    """Append-only deliveries.jsonl next to mcp_calls.jsonl."""

    def __init__(self, checkpoint_observations_dir: Path) -> None:
        self.path = checkpoint_observations_dir / "deliveries.jsonl"
        self._lock = Lock()

    def append(self, record: DeliveryRecord) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(record.model_dump_json() + "\n")

    def read(self) -> list[DeliveryRecord]:
        if not self.path.exists():
            return []
        return [DeliveryRecord.model_validate_json(line) for line in self.path.read_text().splitlines() if line.strip()]

    def retime(self, actor_id: str, old_due_at: str, new_due_at: str) -> None:
        """A wake moved earlier: the deliveries it attends are now attended at `new_due_at`."""
        with self._lock:
            if not self.path.exists():
                return
            lines = []
            for line in self.path.read_text().splitlines():
                if line.strip():
                    r = DeliveryRecord.model_validate_json(line)
                    if r.recipient_actor_id == actor_id and r.due_at == old_due_at:
                        r.due_at = new_due_at
                        line = r.model_dump_json()
                lines.append(line)
            self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def scheduled_counts(self) -> Counter[str]:
        """How many reactive wakes have been scheduled so far, by coworker."""
        return Counter(r.recipient_actor_id for r in self.read() if r.scheduled)


def _as_dict(value) -> dict:
    """`value` if it is a dict, else `{}`.

    Recorded arguments are whatever the model sent, so a JSON string may sit where an object belongs;
    `x.get("k") or {}` lets a non-empty string through and the next `.get()` raises."""
    return value if isinstance(value, dict) else {}


def mail_attachment_names(args: dict) -> list[str]:
    """The attachment basenames a recorded mail write carried; a forward's files are in the mbox, not the args (see `_mail_item`)."""
    inp = _as_dict(_as_dict(args).get("input"))
    paths = inp.get("attachments")
    if not isinstance(paths, list):
        return []
    return [str(p).rstrip("/").rsplit("/", 1)[-1] for p in paths if p]


def _mail_item(call: dict | None) -> tuple[str, str, list[str]]:
    """(subject, body, attachment names) of a delivered mail as the recipient finds it: the stored copy, else the call."""
    args = _as_dict((call or {}).get("arguments"))
    inp = _as_dict(args.get("input"))
    stored = stored_mail(mail_id_of(call))
    if stored is not None:
        return stored["subject"], stored["body"], stored["attachments"]
    subject = inp.get("subject")
    return (subject if isinstance(subject, str) else "", str(inp.get("body") or ""), mail_attachment_names(args))


def _render_directed(cfg: DeliveriesConfig, record: DeliveryRecord, call: dict | None) -> str:
    """One directed item, verbatim: no summarizing and no hints."""
    sender = cfg.names.get(record.sender_actor_id, record.sender_actor_id)
    sender_addr = cfg.emails.get(record.sender_actor_id)
    # Argument values are shape-checked because `or {}` does not guard a wrong type.
    args = _as_dict((call or {}).get("arguments"))
    if record.app == "mail":
        inp = _as_dict(args.get("input"))
        from_email = inp.get("from_email")
        if isinstance(from_email, str) and from_email.strip():
            sender_addr = from_email.strip()
            owner = next((a for a, e in cfg.emails.items() if e.lower() == sender_addr.lower()), None)
            sender = cfg.names.get(owner, owner) if owner else sender_addr
        head = f"Mail from {sender}"
        if sender_addr and sender != sender_addr:
            head += f" <{sender_addr}>"
        subject, body, names = _mail_item(call)
        if subject:
            head += f' — subject: "{subject}"'
        mail_id = mail_id_of(call)
        if mail_id:
            head += f" (Mail ID: {mail_id})"
        if names:
            body = (body + "\n\n" if body else "") + (
                "[Attached: "
                + ", ".join(names)
                + " — read this mail, then open_attachment(...) to view an attachment.]"
            )
    else:
        request = _as_dict(args.get("request"))
        space = cfg.chat_space(record.space_id)
        where = space.kind if space else "chat"
        label = {"dm": f"Chat DM ({record.space_id})", "channel": f"Chat post in #{record.space_id}"}.get(
            where, "Chat message"
        )
        thread = chat_thread_of(call)
        if where == "channel" and thread and thread[1]:
            label = f"Chat reply in #{record.space_id} (thread {thread[0]})"
        via_note = {"mention": " (you were @mentioned)", "watch": " (a channel you watch)"}.get(record.via, "")
        head = f"{label} from {sender}{via_note}"
        body = request.get("message") or ""
    quoted = "\n".join(f"  | {line}" for line in str(body).splitlines()) or "  | (empty)"
    return f"{head}:\n{quoted}"


def build_wake_directive(
    cfg: DeliveriesConfig,
    actor_id: str,
    directed: list[DeliveryRecord],
    calls_by_seq: dict[int, dict],
    ambient: list[dict],
) -> str | None:
    """The wake payload: everything directed at this coworker since its cursor, verbatim (including
    deliveries that did not cause the wake), plus an ambient digest per channel. None when nothing was
    directed, so the caller skips the wake."""
    if not directed:
        return None
    items = [
        _render_directed(cfg, r, calls_by_seq.get(r.source_call_sequence))
        for r in sorted(directed, key=lambda r: r.source_call_sequence)
    ]
    numbered = "\n\n".join(f"{i}. {item}" for i, item in enumerate(items, start=1))
    plural = "items" if len(items) > 1 else "item"
    out = f"New {plural} arrived for you:\n\n{numbered}"

    by_channel: dict[str, list[dict]] = {}
    for post in ambient:
        by_channel.setdefault(post["channel_id"], []).append(post)
    if by_channel:
        lines = []
        for chan, posts in sorted(by_channel.items()):
            latest = posts[-1]
            sender = cfg.names.get(latest["sender_actor_id"], latest["sender_actor_id"])
            first_line = str(latest["message"]).splitlines()[0] if latest["message"] else ""
            n = len(posts)
            lines.append(f'  #{chan} — {n} new post{"s" if n > 1 else ""} (latest, {sender}: "{first_line}")')
        out += "\n\nAlso new on your surfaces since your last turn:\n" + "\n".join(lines)
    return out


# A coworker's comm writes go through four verbs; the harness binds thread, channel, addressing and
# identity from the wake context persisted when the payload was assembled. `compile_verb` is pure:
# it returns the real tool call, or a VerbError whose message is the tool error the coworker sees.
VERB_TOOLS = frozenset({"reply", "post", "write", "do_nothing"})
VERB_DISPATCH_KEY = "cb_verb_dispatch"  # meta marker for a facade-compiled call
EVENT_ID_KEY = "cb_event_id"  # meta: the event a coordinator-dispatched call is made for


class VerbError(ValueError):
    """A verb call the harness cannot bind; the message is shown to the coworker as a tool error."""


def wake_context_items(directed: list[DeliveryRecord], calls_by_seq: dict) -> list[dict]:
    """Per-item binding facts for a coworker's verbs, in the wake payload's order so reply(item=N) resolves.

    Mail items carry `reply_to_mail_id` and `attachments`; chat items carry `thread` and `in_thread`."""
    items = []
    for d in sorted(directed, key=lambda r: r.source_call_sequence):
        call = calls_by_seq.get(d.source_call_sequence) or {}
        entry = {
            "app": d.app,
            "space_id": d.space_id,
            "via": d.via,
            "sender_actor_id": d.sender_actor_id,
            "source_call_sequence": d.source_call_sequence,
        }
        if d.app == "mail":
            entry["reply_to_mail_id"] = mail_id_of(call)
            entry["attachments"] = _mail_item(call)[2]
        elif thread := chat_thread_of(call):
            entry["thread"], entry["in_thread"] = thread
        items.append(entry)
    return items


def _wake_attachment_source(mail_items: list[dict], name: str) -> str | None:
    """The newest received mail carrying an attachment named ``name``, which `write(attach=...)` forwards, or None."""
    want = name.strip()
    for it in reversed(mail_items):
        if it.get("app") == "mail" and want in (it.get("attachments") or []):
            return it.get("reply_to_mail_id")
    return None


def _received_mail(mail_items: list[dict], mail_id: str) -> dict:
    """The received mail item whose Mail ID is ``mail_id``, angle brackets optional."""
    want = mail_id.strip().strip("<>")
    for it in mail_items:
        received = it.get("reply_to_mail_id")
        if it.get("app") == "mail" and received and received.strip("<>") == want:
            return it
    raise VerbError(
        f"no mail with Mail ID {mail_id!r} reached you — pass the Mail ID shown on the item you are answering."
    )


def _reply_target(wake_items: list[dict], mail_items: list[dict], args: dict) -> dict:
    """The item a reply answers: the mail named by `mail_id`, else this turn's item `item`."""
    mail_id = args.get("mail_id")
    if isinstance(mail_id, str) and mail_id.strip():
        return _received_mail(mail_items, mail_id)
    if not wake_items:
        raise VerbError(
            "nothing new arrived for you this turn — pass mail_id=<the Mail ID of "
            "the mail you are answering>, or use post(space, words) or "
            "write(person, subject, words)."
        )
    item_no = args.get("item")
    if item_no is None:
        if len(wake_items) > 1:
            raise VerbError(
                f"your wake carried {len(wake_items)} items — pass "
                f"item=<1..{len(wake_items)}> or mail_id=<Mail ID> to say "
                "which you are replying to."
            )
        item_no = 1
    if not isinstance(item_no, int) or not (1 <= item_no <= len(wake_items)):
        raise VerbError(f"item must be 1..{len(wake_items)}.")
    return wake_items[item_no - 1]


def _cast_address(cfg: DeliveriesConfig, person: str) -> tuple[str, str]:
    """Resolve a `write()` target (actor id, display name or address) to (actor_id, address).

    Only the cast and then the workplace directory (actor id "") resolve, so a coworker cannot invent recipients."""
    p = person.strip()
    for actor_id, addr in cfg.emails.items():
        if p == actor_id or p.lower() == addr.lower() or p == cfg.names.get(actor_id):
            return actor_id, addr
    for addr, name in cfg.directory.items():
        if p.lower() == addr.lower() or p == name:
            return "", addr
    known = sorted({*(cfg.names.get(a, a) for a in cfg.emails), *cfg.directory.values()})
    raise VerbError(f"unknown person {person!r} — known people: {', '.join(known)}")


def _people(value) -> list[str]:
    """A `write()` recipient argument — one name, a comma-separated string, or a list — as names."""
    items = value if isinstance(value, list) else str(value or "").split(",")
    return [p.strip() for p in items if isinstance(p, str) and p.strip()]


_SUBJECT_WIDTH = 78


def _default_subject(words: str) -> str:
    """Subject for a `write()` that gave none: the body's first non-empty line, cut to `_SUBJECT_WIDTH`.

    Never taken from a wake item: a "Re:" with no In-Reply-To is a broken thread, and continuing one is `reply`'s job."""
    first_line = next(line.strip() for line in words.splitlines() if line.strip())
    if len(first_line) <= _SUBJECT_WIDTH:
        return first_line
    return first_line[: _SUBJECT_WIDTH - 1].rstrip() + "…"


def _chat_reply(cfg: DeliveriesConfig, item: dict, words: str, in_thread: bool) -> dict:
    """A chat item's reply: in its channel thread when it was a thread reply or one was asked for, else a top-level post."""
    space = cfg.chat_space(item["space_id"])
    thread = item.get("thread")
    if space is not None and space.kind == "channel" and thread and (item.get("in_thread") or in_thread):
        return {
            "tool": "chat_server_reply_to_thread",
            "arguments": {"request": {"channel_id": item["space_id"], "topic_id": thread, "message": words}},
        }
    return {
        "tool": "chat_server_post_message",
        "arguments": {"request": {"channel_id": item["space_id"], "message": words}},
    }


def _chat_post(space_id: str, words: str, thread, new_thread) -> dict:
    """A `post()` as the chat call: a reply in `thread` when it names one, else a new message,
    which starts its thread under `new_thread` when that names an id."""
    thread, new_thread = (t.strip() if isinstance(t, str) and t.strip() else None for t in (thread, new_thread))
    if thread and new_thread:
        raise VerbError("pass thread to post inside a thread, or new_thread to start one, not both.")
    if thread:
        return {
            "tool": "chat_server_reply_to_thread",
            "arguments": {"request": {"channel_id": space_id, "post_id": thread, "message": words}},
        }
    request = {"channel_id": space_id, "message": words}
    if new_thread:
        request["topic_id"] = new_thread
    return {"tool": "chat_server_post_message", "arguments": {"request": request}}


def _cc_and_reply_headers(cfg: DeliveriesConfig, args: dict) -> dict:
    """The `cc` and `in_reply_to` a `write()` names, as mail headers; empty when it names neither."""
    headers = {}
    if cc := [_cast_address(cfg, person)[1] for person in _people(args.get("cc"))]:
        headers["cc"] = cc
    in_reply_to = args.get("in_reply_to")
    if isinstance(in_reply_to, str) and in_reply_to.strip():
        mail_id = in_reply_to.strip()
        headers["in_reply_to"] = mail_id if mail_id.startswith("<") else f"<{mail_id}>"
    return headers


def _forward(original_mail_id: str, to_addr, words: str, args: dict) -> dict:
    """A `write()` that sends along a received attachment, as a forward of the mail that carried it."""
    if _people(args.get("cc")) or args.get("in_reply_to"):
        raise VerbError(
            "a forward of what you received can't cc or answer a mail; "
            "name everyone in person, and leave out in_reply_to."
        )
    return {
        "tool": "mail_server_forward_mail",
        "arguments": {"input": {"original_mail_id": original_mail_id, "to_email": to_addr, "body": words}},
    }


def _post_call(cfg: DeliveriesConfig, actor_id: str, words: str, args: dict) -> dict:
    """A `post()` as the chat call, in a space the coworker belongs to."""
    space_id = args.get("space")
    if isinstance(space_id, str):
        space_id = space_id.removeprefix("#")
    space = cfg.chat_space(space_id) if isinstance(space_id, str) else None
    if space is None:
        mine = sorted(s.id for s in cfg.spaces if s.app == "chat" and actor_id in s.members)
        raise VerbError(f"unknown space {space_id!r} — your spaces: {', '.join(mine)}")
    if actor_id not in space.members:
        raise VerbError(f"you are not a member of {space_id!r}.")
    return _chat_post(space_id, words, args.get("thread"), args.get("new_thread"))


def _write_call(cfg: DeliveriesConfig, actor_id: str, mail_items: list[dict], words: str, args: dict) -> dict:
    """A `write()` as the mail call: a fresh mail, or a forward when it sends along a received attachment."""
    people = _people(args.get("person"))
    if not people:
        raise VerbError("write requires 'person' (a name or address from your workplace).")
    to_addrs = [_cast_address(cfg, person)[1] for person in people]
    to_addr = to_addrs[0] if len(to_addrs) == 1 else to_addrs
    from_addr = cfg.emails.get(actor_id)
    if not from_addr:
        raise VerbError("you have no mail address in this workplace; use post() instead.")
    attach = args.get("attach")
    if isinstance(attach, str) and attach.strip():
        att = attach.strip()
        src = _wake_attachment_source(mail_items, att)
        if src:  # forward the mail that carried it
            return _forward(src, to_addr, words, args)
        if "/" not in att:
            raise VerbError(
                f"attach {att!r} is neither an attachment on your recent items nor a file "
                "path — pass the exact attachment name shown on a wake item, or a file path."
            )
    subject = args.get("subject")
    if not (isinstance(subject, str) and subject.strip()):
        subject = _default_subject(words)
    payload = {"from_email": from_addr, "to_email": to_addr, "subject": subject, "body": words}
    payload.update(_cc_and_reply_headers(cfg, args))
    if isinstance(attach, str) and "/" in attach:  # a file from the caller's drive
        payload["attachments"] = [attach.strip()]
    return {"tool": "mail_server_send_mail", "arguments": {"input": payload}}


def compile_verb(
    cfg: DeliveriesConfig,
    actor_id: str,
    wake_items: list[dict],
    verb: str,
    args: dict,
    earlier_mail: list[dict] | None = None,
) -> dict | None:
    """The real app call for a verb (None for do_nothing — record-only). Raises VerbError
    with a VCA-facing message on anything unbindable. `wake_items` is this turn's payload;
    `earlier_mail` is mail from earlier wakes, which reply(mail_id=...) may still answer."""
    mail_items = [*(earlier_mail or []), *wake_items]
    words = args.get("words")
    if verb != "do_nothing" and not (isinstance(words, str) and words.strip()):
        raise VerbError(f"{verb} requires non-empty 'words'.")

    if verb == "do_nothing":
        return None

    if verb == "reply":
        item = _reply_target(wake_items, mail_items, args)
        if item.get("app") == "mail":
            mail_id = item.get("reply_to_mail_id")
            if not mail_id:
                raise VerbError("that item has no reply-able mail thread; use write() to start a fresh mail instead.")
            # reply_all widens recipients to the original's From+To+Cc; chat replies ignore it.
            tool = "mail_server_reply_all_mail" if args.get("reply_all") else "mail_server_reply_mail"
            reply_input = {"original_mail_id": mail_id, "body": words}
            attach = args.get("attach")
            if isinstance(attach, str) and attach.strip():
                if "/" in attach:  # a file from the caller's drive
                    reply_input["attachments"] = [attach.strip()]
                else:
                    raise VerbError(
                        "reply attach must be a file path; to send along an attachment you "
                        "received, use write(person, ..., attach=<name>) to forward it."
                    )
            return {"tool": tool, "arguments": {"input": reply_input}}
        return _chat_reply(cfg, item, words, args.get("in_thread") is True)

    if verb == "post":
        return _post_call(cfg, actor_id, words, args)

    if verb == "write":
        return _write_call(cfg, actor_id, mail_items, words, args)

    raise VerbError(f"unknown verb {verb!r}")
