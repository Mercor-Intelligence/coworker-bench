import json
import os
import re
import uuid
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from app_kit import write_json
from app_kit.tool import Refusal
from utils.path import resolve_chat_path
from utils.simclock import now as clock_now

# Must match SEED_CHAT_DATE_FMT in src/coworker_bench/compiler/chat_seed.py; the run views parse it back.
CHAT_DATE_FMT = "%A, %B %d, %Y at %I:%M:%S %p %Z"
# The zone is the clock's own offset, spelled `UTC` or `UTC±HH:MM`, which strptime's %Z cannot read.
_CHAT_DATE_RE = re.compile(r"^(?P<text>.+ [AP]M) UTC(?P<offset>[+-]\d{2}:\d{2})?$")


def save_json(directory: str, filename: str, data: dict[str, Any]) -> None:
    write_json(os.path.join(resolve_chat_path(directory), filename), data, indent=2, ensure_ascii=False)


def _real_path_in_chat_root(file_path: str) -> str | None:
    """``file_path`` with every link followed, or None when that lands outside the chat data root."""
    root = os.path.realpath(resolve_chat_path(""))
    real = os.path.realpath(file_path)
    return real if real.startswith(root + os.sep) else None


def load_json(directory: str, filename: str) -> dict[str, Any] | None:
    """JSON under the chat data root. A missing file, or one outside the root by `..` or a link, reads as missing."""
    real = _real_path_in_chat_root(os.path.join(resolve_chat_path(directory), filename))
    if real is None or not os.path.isfile(real):
        return None

    with open(real, encoding="utf-8") as f:
        return json.load(f)


def _plain_name(name: str) -> bool:
    return bool(name) and name not in (".", "..") and not any(c in name for c in "/\\\0")


def group_dir(channel_id: str) -> str:
    """The folder of one channel or DM.

    Any spelling other than the plain folder name (`press_floor/`, `./dm_priya`) is refused: the world matches ids
    exactly, so a post under such an id would reach no one and fire no trigger.
    """
    if not _plain_name(channel_id):
        raise Refusal("not_found", f"Group {channel_id} not found")
    return f"Groups/{channel_id}"


def user_dir(user_id: str) -> str:
    """The folder of one person's profile; only a plain folder name is accepted."""
    if not _plain_name(user_id):
        raise Refusal("not_found", f"User {user_id} not found")
    return f"Users/{user_id}"


def get_formatted_date() -> str:
    return clock_now().strftime(CHAT_DATE_FMT)


def parse_chat_date(created_date: str | None) -> datetime | None:
    match = _CHAT_DATE_RE.match(created_date or "")
    if match is None:
        return None
    try:
        naive = datetime.strptime(match["text"], CHAT_DATE_FMT.removesuffix(" %Z"))
    except ValueError:
        return None
    offset = match["offset"]
    if not offset:
        return naive.replace(tzinfo=UTC)
    delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[4:6]))
    return naive.replace(tzinfo=timezone(-delta if offset[0] == "-" else delta))


def list_directories(parent_path: str) -> list[str]:
    full_path = resolve_chat_path(parent_path)

    if not os.path.exists(full_path):
        return []

    return sorted([d for d in os.listdir(full_path) if os.path.isdir(os.path.join(full_path, d))])


def generate_topic_id() -> str:
    return "".join([c for c in uuid.uuid4().hex[:11] if c.isalnum()])


def generate_message_id(group_id: str, topic_id: str, is_reply: bool = False) -> str:
    """A message id of the form {group_code}/{topic_id}/{unique_id}."""
    group_code = group_id.replace("Space ", "")

    if is_reply:
        unique_id = "".join([c for c in uuid.uuid4().hex[:11] if c.isalnum()])
    else:
        unique_id = topic_id

    return f"{group_code}/{topic_id}/{unique_id}"
