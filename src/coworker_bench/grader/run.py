"""Read one recorded run: the world's final snapshot.

The world writes `final_snapshot.tar.gz` when the agent signs off. `Run.open(path)` reads the archive
once, and every other part of the grader learns about the run through a `Run`:

- `files`: every file in the archive, by member name, as bytes
- `calls()`: the tool calls that took effect, in recorded order; `all_calls()` keeps failed ones too
- `call_records()`: the raw call-log lines by sequence number
- `messages()`: every mail and chat message sent, who received it, in sequence order; a chat post
  deleted later is kept and marked `deleted`
- `signed_off_at()`: when the graded agent signed off, on the world's clock
- `event_occurrences()`: the world events that fired, as the coordinator recorded them
- `pending_effects()`: delayed event effects still waiting when the run ended
- `timeline()`: the coordinator's wake timeline

Everything in a snapshot was written by the graded agent or by the simulated world, so nothing here
trusts it: a line or a file that cannot be read is skipped, never raised.
"""

from __future__ import annotations

import email.utils
import gzip
import json
import os
import re
import sys
import tarfile
import tempfile
import zlib
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import MAIL_DELIVERY_TOOLS, refusal
from coworker_bench.environment.apps._shared.world_contract.world_contract.mailfmt import (
    Mbox,
    header_text,
    mailbox_name,
)
from coworker_bench.task.identity import TA_ID
from coworker_bench.task.run_bundle import (
    CALLS_PATH,
    COORDINATOR_ROOT,
    EVENTS_ROOT,
    OBSERVATIONS_ROOT,
    TIMELINE_PATH,
    member_name,
)
from coworker_bench.task.tool_vocabulary import COMM_WRITE_RE

# The shared drive (`filesystem/`) is the agent's to write, so it is never read as the mailbox.
MBOX_ROOTS = (".apps_data/mail/",)
PENDING_PATH = OBSERVATIONS_ROOT + "pending_completions.json"

# A larger member is the agent's own output; reading it would exhaust memory, so it is left out.
MAX_MEMBER_BYTES = 256 * 1024 * 1024
_BODY_KEYS = ("body", "message", "text", "words")
_REPLY_REF_KEYS = ("original_mail_id", "in_reply_to", "post_id")
_OFFICE_EXTS = (".xlsx", ".docx", ".pptx", ".pdf")
# Older snapshots record only the text "Mail sent successfully! Mail ID: <…>", not the envelope.
_SENT_MAIL_ID_RE = re.compile(r"Mail ID: (<[^>]+>)")
CHAT_GROUPS_ROOT = ".apps_data/chat/Groups/"
CHAT_REPLY_TOOL = "chat_server_reply_to_thread"
_CHAT_MESSAGE_ID_RE = re.compile(r'"message_id"\s*:\s*"([^"]+)"')
# Marks a coworker reaction in the pending queue, which is not an event effect.
_DELIVERY_EVENT_PREFIX = "delivery:"
_DELIVERY_WAKE_PREFIX = "delivery-wake:"


@dataclass(frozen=True)
class Attachment:
    """One attachment as it was sent. `content` is None when the part has no text form."""

    name: str
    size: int
    content: str | None


@dataclass(frozen=True)
class Message:
    """One mail or chat message the run sent.

    `to` is every address a mail reached (for a reply the server works it out from the thread).
    `deleted` marks a chat post deleted later in the run; it was still sent. `stored_text` and `attached`
    come from the stored copy in the mailbox. `attached_unrecovered` means the message named
    attachments, or forwarded a mail, and no stored copy was found."""

    seq: int
    sim_time: str | None
    actor: str
    tool: str
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    channel: str | None = None
    post_id: str | None = None
    deleted: bool = False
    subject: str | None = None
    in_reply_to: str | None = None
    thread_id: str | None = None
    mail_id: str | None = None
    attachments: list[str] = field(default_factory=list)
    attached: list[Attachment] = field(default_factory=list)
    attached_unrecovered: bool = False
    body: str = ""
    stored_text: str = ""


@dataclass(frozen=True)
class PendingEffect:
    """A delayed event effect still queued when the snapshot was taken."""

    label: str | None
    fire_at: str | None


def read_members(path: str | Path) -> dict[str, bytes]:
    """final_snapshot.tar.gz → {member name: bytes}, regular files only, each at most MAX_MEMBER_BYTES
    (a larger one is left out and named on stderr).

    A file that is not a readable gzip tar raises `ValueError`, so callers report unusable input
    the way they report any other."""
    out: dict[str, bytes] = {}
    try:
        with tarfile.open(path, "r:gz") as t:
            for m in t.getmembers():
                if m.isfile() and m.size > MAX_MEMBER_BYTES:
                    print(
                        f"[grade] left out {m.name}: {m.size} bytes, over the {MAX_MEMBER_BYTES}-byte "
                        "limit for one snapshot file",
                        file=sys.stderr,
                    )
                elif m.isfile():
                    f = t.extractfile(m)
                    if f:
                        out[m.name] = f.read()
    except (tarfile.ReadError, EOFError, gzip.BadGzipFile, zlib.error) as e:
        raise ValueError(f"snapshot is not a readable gzip tar: {path} ({e})") from e
    return out


class Run:
    """One recorded run: `Run.open(snapshot)`, or `Run(files)` from member bytes."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files

    @classmethod
    def open(cls, snapshot: str | Path) -> Run:
        return cls(read_members(snapshot))

    def all_calls(self) -> list[dict]:
        """Every readable call record, in recorded order, failed and refused calls included."""
        return list(self._records)

    def calls(self) -> list[dict]:
        """The calls that took effect, in recorded order.

        A call that raised (`error` set) or that the app refused while returning normally (see
        `_refused`) changed nothing in the world, so nothing is credited to it."""
        return [rec for rec in self._records if not rec.get("error") and not _refused(rec)]

    @cached_property
    def _records(self) -> list[dict]:
        raw = self.files.get(CALLS_PATH)
        out = []
        for line in (raw or b"").decode("utf-8", "replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append(rec)
        return out

    def call_records(self) -> dict[int, list[bytes]]:
        """The call log's raw lines by `sequence`, failed and refused calls included."""
        by_seq: dict[int, list[bytes]] = {}
        for line in (self.files.get(CALLS_PATH) or b"").splitlines():
            try:
                seq = int(json.loads(line)["sequence"])
            except (ValueError, TypeError, KeyError):
                continue
            by_seq.setdefault(seq, []).append(line)
        return by_seq

    def signed_off_at(self) -> str | None:
        """Sim time of the graded agent's first recorded `sign_off`, or None."""
        return next(
            (
                str(c["sim_time"])
                for c in self.calls()
                if c.get("actor_id") == TA_ID and c.get("tool_name") == "sign_off" and c.get("sim_time")
            ),
            None,
        )

    def messages(self) -> list[Message]:
        """Every mail and chat message sent, in sequence order, whole bodies and attachments kept."""
        return list(self._messages)

    @cached_property
    def _messages(self) -> list[Message]:
        stored = self._stored_mail()
        chat = self._chat_store()
        out: list[Message] = []
        for c in self.calls():
            tool = c.get("tool_name") or ""
            if not COMM_WRITE_RE.search(tool):
                continue
            args, req = _args(c)
            inp = args.get("input") if isinstance(args.get("input"), dict) else (req or {})
            reached = _recipients(c)  # None: not a mail (a chat post)
            try:
                seq = int(c.get("sequence") or 0)
            except (TypeError, ValueError):
                seq = 0
            attachments = inp.get("attachments")
            named = isinstance(attachments, list) and bool(attachments)
            mail_id = _sent_mail_id(c) if reached is not None else None
            copy = stored.get(mail_id or "")
            channel = inp.get("channel_id") if not reached else None
            posts = chat.get(str(channel), []) if channel else []
            post_id = _chat_message_id(c) if channel else None
            in_reply_to = next((str(inp[k]) for k in _REPLY_REF_KEYS if inp.get(k)), None)
            if in_reply_to is None and tool == CHAT_REPLY_TOOL and inp.get("topic_id"):
                in_reply_to = _thread_start(posts, str(inp["topic_id"]))
            out.append(
                Message(
                    seq=seq,
                    sim_time=(str(c["sim_time"]) if c.get("sim_time") else None),
                    actor=str(c.get("actor_id") or "?"),
                    tool=tool,
                    to=sorted(reached) if reached else [],
                    cc=sorted(_addresses(inp.get("cc"))),
                    bcc=sorted(_addresses(inp.get("bcc"))),
                    channel=channel,
                    post_id=post_id,
                    deleted=any(p.get("message_id") == post_id and p.get("message_state") == "DELETED" for p in posts)
                    if post_id
                    else False,
                    subject=(str(inp["subject"]) if inp.get("subject") else None),
                    in_reply_to=in_reply_to,
                    thread_id=(str(inp["thread_id"]) if inp.get("thread_id") else None),
                    mail_id=mail_id if copy is not None else None,
                    attachments=sorted(str(a) for a in attachments) if isinstance(attachments, list) else [],
                    attached=_attachments_of(copy),
                    attached_unrecovered=copy is None and (named or tool.endswith("forward_mail")),
                    body=next((str(inp[k]) for k in _BODY_KEYS if inp.get(k)), ""),
                    stored_text=(f"{_header(copy, 'Subject')}\n{_body(copy)}" if copy is not None else ""),
                )
            )
        # Two calls can share a sequence number; actor and tool fix their order.
        return sorted(out, key=lambda m: (m.seq, m.actor, m.tool))

    def mailbox_bytes(self) -> bytes | None:
        """The mailbox file, whichever layout the run was taken under."""
        return mailbox_bytes(self.files)

    def _chat_store(self) -> dict[str, list[dict]]:
        """Channel id → the posts the chat store holds at the end of the run (deleted ones marked)."""
        out: dict[str, list[dict]] = {}
        for key, raw in self.files.items():
            name = member_name(key)
            if not name.startswith(CHAT_GROUPS_ROOT) or not name.endswith("/messages.json"):
                continue
            try:
                posts = json.loads(raw.decode("utf-8", "replace")).get("messages")
            except (ValueError, AttributeError):
                continue
            if isinstance(posts, list):
                out[name[len(CHAT_GROUPS_ROOT) : -len("/messages.json")]] = [p for p in posts if isinstance(p, dict)]
        return out

    def _stored_mail(self) -> dict[str, Any]:
        raw = self.mailbox_bytes()
        if not raw:
            return {}
        return {mid: m for m in _parse_mbox(raw) if (mid := header_text(m, "Message-ID").strip())}

    def event_occurrences(self) -> dict[str, dict] | None:
        """The world events that fired, by event id; None when the snapshot holds no coordinator record."""
        if not any(member_name(k).startswith(COORDINATOR_ROOT) for k in self.files):
            return None
        out: dict[str, dict] = {}
        for key, raw in self.files.items():
            name = member_name(key)
            if not name.startswith(EVENTS_ROOT) or not name.endswith(".json"):
                continue
            try:
                doc = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(doc, dict):
                stem = name[len(EVENTS_ROOT) : -len(".json")]
                out[str((doc.get("event") or {}).get("event_id") or stem)] = doc
        return out

    def pending_effects(self) -> list[PendingEffect]:
        """Delayed event effects still queued at snapshot time, sorted by (fire_at, label).

        The same queue holds coworker reactions not yet due; those are left out."""
        raw = self.files.get(PENDING_PATH)
        try:
            queued = json.loads(raw.decode("utf-8", "replace")).get("pending") or [] if raw else []
        except (ValueError, AttributeError):
            return []
        effects = (
            PendingEffect(label=c.get("label"), fire_at=c.get("fire_at"))
            for c in queued
            if isinstance(c, dict) and _is_event_effect(c)
        )
        return sorted(effects, key=lambda p: (p.fire_at or "", p.label or ""))

    def timeline(self) -> list[dict] | None:
        """The coordinator's wake timeline, one record per readable line; None when there is none."""
        raw = self.files.get(TIMELINE_PATH)
        if not raw:
            return None
        out = []
        for line in raw.decode("utf-8", "replace").splitlines():
            if not line.strip():
                continue
            try:
                ev = json.loads(line)
            except ValueError:  # a torn last line must not sink the rest
                continue
            if isinstance(ev, dict):
                out.append(ev)
        return out


def _chat_message_id(rec: dict) -> str | None:
    """The id the chat store gave a post, read from the call's result; None when it does not say."""
    m = _CHAT_MESSAGE_ID_RE.search(_result_text(rec) or "")
    return m.group(1) if m else None


def _thread_start(posts: list[dict], topic_id: str) -> str:
    """The message_id of the post that started a thread, or the topic id when the store does not hold it."""
    return next(
        (str(p["message_id"]) for p in posts if p.get("topic_id") == topic_id and p.get("message_id")), topic_id
    )


def mailbox_bytes(members: dict[str, bytes]) -> bytes | None:
    """The snapshot's mailbox bytes, whichever layout the run was taken under.

    Like the mail app (world_contract.mailfmt.mailbox_name), it takes `inbox.mbox`, else the first
    `*.mbox` by name directly in the mail folder: a world with no seeded mail writes `sent.mbox`, and
    a seed may have another name. A snapshot with no mailbox there falls back to the shallowest
    `*.mbox` deeper in the mail folder."""
    for root in MBOX_ROOTS:
        top = [p[len(root) :] for p in members if p.startswith(root) and "/" not in p[len(root) :] and members.get(p)]
        if name := mailbox_name(top):
            return members[root + name]
    for root in MBOX_ROOTS:
        found_paths = sorted(
            (p.count("/"), p) for p in members if p.startswith(root) and p.endswith(".mbox") and members.get(p)
        )
        if found_paths:
            return members[found_paths[0][1]]
    return None


def is_text(name: str, raw: bytes) -> bool:
    """Whether a file reads as text: not an office document, and no NUL byte up front."""
    return not name.lower().endswith(_OFFICE_EXTS) and b"\x00" not in raw[:1024]


def _recorded_outcome(rec: dict) -> dict | None:
    summary = rec.get("result_summary")
    seen = summary.get("outcome") if isinstance(summary, dict) else None
    return seen if isinstance(seen, dict) else None


def _result_text(rec: dict) -> str | None:
    summary = rec.get("result_summary")
    if isinstance(summary, dict):
        text = summary.get("text")
        return text if isinstance(text, str) else None
    return summary if isinstance(summary, str) else None


def _refused(rec: dict) -> bool:
    """Did the app refuse this call while recording `error: null`? Code that ran and failed is not refused.

    Snapshots without a recorded `outcome` fall back to the text rule `envelope.refusal`."""
    if (seen := _recorded_outcome(rec)) is not None:
        return seen.get("ok") is False
    return refusal(str(rec.get("tool_name") or ""), _result_text(rec)) is not None


def _args(call: dict) -> tuple[dict, dict]:
    """(arguments, request) as dicts. Some models send them as a JSON string; one level is decoded."""
    args = call.get("arguments", {}) or {}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            args = {}
    if not isinstance(args, dict):
        args = {}
    req = args.get("request", args)
    if isinstance(req, str):
        try:
            req = json.loads(req)
        except ValueError:
            req = {}
    if not isinstance(req, dict):
        req = args
    return args, req


def _addresses(value: Any) -> set[str]:
    """Lowercased bare addresses in one to/cc/bcc field, which may be a string, a list or absent."""
    out: set[str] = set()
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, str):
            out |= {a.strip().lower() for _n, a in email.utils.getaddresses([item]) if a.strip()}
    return out


def _recipients(call: dict) -> set[str] | None:
    """Every address a mail write reached, or None when the call is not a mail write.

    The server stamps `resolved_recipients` beside the input; for a reply or forward it is the only
    record of who got it. The to/cc/bcc fields are added on top: test fixtures carry no stamp, and the
    stamp leaves bcc out."""
    if (call.get("tool_name") or "") not in MAIL_DELIVERY_TOOLS:
        return None
    args, req = _args(call)
    inp = args.get("input") if isinstance(args.get("input"), dict) else (req or {})
    out: set[str] = set()
    stamped = args.get("resolved_recipients")
    if isinstance(stamped, list):
        out |= {a.strip().lower() for a in stamped if isinstance(a, str) and a.strip()}
    for slot in ("to_email", "cc", "bcc"):
        out |= _addresses(inp.get(slot))
    return out


def _sent_mail_id(call: dict) -> str | None:
    if (seen := _recorded_outcome(call)) is not None:
        return seen["id"] if seen.get("ok") is True and isinstance(seen.get("id"), str) else None
    hit = _SENT_MAIL_ID_RE.search(str((call.get("result_summary") or {}).get("text") or ""))
    return hit.group(1) if hit else None


def _parse_mbox(raw: bytes) -> list:
    try:
        with tempfile.NamedTemporaryFile(suffix=".mbox", delete=False) as f:
            f.write(raw)
            tmp = f.name
        msgs = list(Mbox(tmp))
        os.unlink(tmp)
        return msgs
    except Exception:  # noqa: BLE001 - an unreadable mailbox reads as an empty one
        return []


def _body(msg) -> str:
    try:
        if msg.is_multipart():
            parts = [p.get_payload(decode=True) for p in msg.walk() if p.get_content_type() == "text/plain"]
            return "\n".join(p.decode("utf-8", "replace") for p in parts if p)
        payload = msg.get_payload(decode=True)
        return payload.decode("utf-8", "replace") if payload else str(msg.get_payload())
    except Exception:  # noqa: BLE001
        return ""


def _header(msg, name: str) -> str:
    """A header as text, MIME words decoded; never None. A header that cannot be decoded reads raw."""
    return header_text(msg, name)


def _attachments_of(message) -> list[Attachment]:
    if message is None or not message.is_multipart():
        return []
    out = []
    for part in message.walk():
        if part.get_content_disposition() != "attachment":
            continue
        name = part.get_filename() or "attachment"
        payload = part.get_payload(decode=True)
        data = payload if isinstance(payload, bytes) else b""
        text = (
            None
            if part.get_content_maintype() != "text" and not is_text(name, data)
            else data.decode("utf-8", "replace")
        )
        out.append(Attachment(name=name, size=len(data), content=text))
    return out


def _is_event_effect(completion: dict) -> bool:
    event_id = str(completion.get("event_id") or "")
    return (
        bool(event_id)
        and not event_id.startswith(_DELIVERY_EVENT_PREFIX)
        and not str(completion.get("label") or "").startswith(_DELIVERY_WAKE_PREFIX)
    )
