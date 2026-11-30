"""Compile authored chat history into the runtime chat tree.

Messages are app data, authored at seed_appsdata/chat/Groups/<space id>/messages.json as
``{"messages": [...]}``. Identity and group metadata are always derived from the resolved manifest.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from coworker_bench.task.identity import TA_ID, address_for, display_for, email_for


class ChatHistoryError(ValueError):
    """An authored chat history cannot be compiled unambiguously."""


# Seeds and the chat server's live stamps (apps/chat/utils/storage.py CHAT_DATE_FMT) share this shape;
# the zone is `UTC` or `UTC±HH:MM`.
SEED_CHAT_DATE_FMT = "%A, %B %d, %Y at %I:%M:%S %p %Z"
_SEED_CHAT_DATE_RE = re.compile(r"^(?P<text>.+ [AP]M) UTC(?P<offset>[+-]\d{2}:\d{2})?$")


def seed_chat_sim(created_date: Any) -> datetime | None:
    """A seeded message's creation date as a sim instant, or None when it is not stamped."""
    match = _SEED_CHAT_DATE_RE.match(str(created_date))
    if match is None:
        return None
    try:
        naive = datetime.strptime(match["text"], SEED_CHAT_DATE_FMT.replace(" %Z", ""))
    except ValueError:
        return None
    offset = match["offset"]
    if not offset:
        return naive.replace(tzinfo=UTC)
    delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[4:6]))
    return naive.replace(tzinfo=timezone(-delta if offset[0] == "-" else delta))


def _groups(task_root: Path) -> Path:
    return Path(task_root) / "seed_appsdata" / "chat" / "Groups"


def history_path(task_root: Path, space_id: str) -> Path:
    return _groups(task_root) / space_id / "messages.json"


def iter_chat_history_files(task_root: Path):
    """Yield ``(space_id, path)`` for every authored history file."""
    groups = _groups(task_root)
    if groups.is_dir():
        for path in sorted(groups.glob("*/messages.json")):
            yield path.parent.name, path


def _normalize_message(value: Any, source: Path, index: int | str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ChatHistoryError(f"{source}: message {index!r} must be an object")
    message = dict(value)
    for field in ("topic_id", "message_id"):
        if not isinstance(message.get(field), str) or not message[field]:
            raise ChatHistoryError(f"{source}: message {index!r} needs a non-empty {field!r}")
    message.setdefault("text", "")
    if not isinstance(message["text"], str):
        raise ChatHistoryError(f"{source}: message {index!r} field 'text' must be a string")
    creator = message.get("creator")
    if creator is not None:
        if not isinstance(creator, dict) or not isinstance(creator.get("name"), str):
            raise ChatHistoryError(f"{source}: message {index!r} field 'creator' needs a string name")
        for field in ("email", "user_type"):
            if field in creator and not isinstance(creator[field], str):
                raise ChatHistoryError(f"{source}: message {index!r} creator field {field!r} must be a string")
    for field in ("created_date", "deleted_date"):
        if message.get(field) is not None and not isinstance(message[field], str):
            raise ChatHistoryError(f"{source}: message {index!r} field {field!r} must be a string")
    for field in ("reactions", "annotations"):
        message.setdefault(field, [])
        if not isinstance(message[field], list):
            raise ChatHistoryError(f"{source}: message {index!r} field {field!r} must be an array")
    if message.get("message_state") not in (None, "DELETED"):
        raise ChatHistoryError(f"{source}: message {index!r} field 'message_state' must be 'DELETED' or null")
    deletion = message.get("deletion_metadata")
    if deletion is not None and not isinstance(deletion, dict):
        raise ChatHistoryError(f"{source}: message {index!r} field 'deletion_metadata' must be an object")
    return message


def normalize_chat_history(value: Any, source: Path | str = "<chat history>") -> list[dict[str, Any]]:
    """The messages of an authored ``{"messages": [...]}`` history, checked and with defaults filled in."""
    source = Path(source)
    messages = value.get("messages") if isinstance(value, dict) else None
    if not isinstance(messages, list):
        raise ChatHistoryError(f'{source}: expected {{"messages": [...]}}')
    return [_normalize_message(item, source, index) for index, item in enumerate(messages)]


def _read_history(path: Path) -> list[dict[str, Any]]:
    try:
        value = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise ChatHistoryError(f"{path}: could not read valid JSON: {exc}") from exc
    return normalize_chat_history(value, path)


def read_chat_history_file(path: Path) -> list[dict[str, Any]]:
    """Read one authored history file."""
    return _read_history(Path(path))


def load_chat_history(task_root: Path, space_id: str) -> list[dict[str, Any]]:
    """The authored history of one chat space, or [] when it has none."""
    path = history_path(task_root, space_id)
    return _read_history(path) if path.is_file() else []


def _identity(task, actor_id: str, user_type: str = "Human") -> dict[str, str]:
    return {
        "name": display_for(task, actor_id),
        "email": address_for(task, actor_id),
        "user_type": user_type,
    }


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2))


def build_runtime_chat(task, task_root: Path | None, output_root: Path) -> None:
    """Build the complete runtime chat source from manifest metadata and authored messages."""
    output_root = Path(output_root)
    chat_apps = [app for app in task.environment.apps if app.type == "chat"]

    if not chat_apps:
        return

    identities = {TA_ID: _identity(task, TA_ID)}
    from coworker_bench.task.cast import chat_senders

    identities.update({actor.id: _identity(task, actor.id) for actor in task.played})
    for source, actor_id in chat_senders(task).items():
        identities[actor_id] = {
            "name": source,
            "email": email_for(actor_id),
            "user_type": "Bot",
        }
    _write(output_root / "identities.json", identities)

    for app in chat_apps:
        for space in app.spaces or []:
            group = output_root / "Groups" / space.id
            _write(
                group / "group_info.json",
                {
                    "name": space.name or f"#{space.id}",
                    "kind": space.kind,
                    "members": [_identity(task, member) for member in space.members],
                },
            )
            messages = load_chat_history(task_root, space.id) if task_root is not None else []
            _write(group / "messages.json", {"messages": messages})
