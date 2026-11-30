"""The mail app's authored store."""

from __future__ import annotations

import email.header
import email.policy
import email.utils
import mailbox
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from coworker_bench.environment.apps._shared.world_contract.world_contract.mailfmt import mailbox_name

# Every `.mbox` a task or build dir seeds; only one is the mailbox (`mailbox_name`) and the task check refuses more.
MBOX_GLOB = "seed_appsdata/mail/*.mbox"


def store_path(root: Path, name: str) -> Path:
    """A mail store file of a task or build dir."""
    return Path(root) / "seed_appsdata" / "mail" / name


def _mbox(path: str | Path) -> list[EmailMessage]:
    box = mailbox.mbox(path)
    return [email.message_from_bytes(box.get_bytes(key), policy=email.policy.default) for key in box.keys()]  # noqa: SIM118 - a mailbox iterates over messages, not keys


def seeded_mailboxes(root: Path) -> list[Path]:
    """Every `.mbox` file a task or build dir seeds, by name."""
    return sorted(p for p in Path(root).glob(MBOX_GLOB) if p.is_file())


def seed_mail(root: Path) -> list[tuple[Path, EmailMessage]]:
    """Every seeded mail of a task or build dir, with the mbox it is stored in.

    Only the mailbox the mail app reads (`mailbox_name`), so what the compiler sees is what the agent sees."""
    boxes = seeded_mailboxes(root)
    name = mailbox_name([box.name for box in boxes])
    return [(box, msg) for box in boxes if box.name == name for msg in _mbox(box)]


def reply_fields(root: Path, message_id: str) -> dict[str, Any] | None:
    """send_mail threading fields for a reply to a seeded mail of a task or build dir, or None."""
    for _, msg in seed_mail(root):
        if (msg.get("Message-ID") or "").strip() != message_id:
            continue
        subject = _header(msg.get("Subject"))
        references = str(msg.get("References") or "").split()
        # Mirrors the threading rule in apps/mail/tools/reply_mail.py.
        return {
            "subject": subject if subject.lower().startswith("re:") else f"Re: {subject}",
            "thread_id": (msg.get("X-Thread-ID") or message_id).strip(),
            "in_reply_to": message_id,
            "references": references if message_id in references else [*references, message_id],
        }
    return None


def _header(value: Any) -> str:
    try:
        return str(email.header.make_header(email.header.decode_header(str(value or ""))))
    except (ValueError, LookupError):
        return str(value or "")
