"""The chat app, for the conformance cases: its seed, its tools, and what it does not do yet."""

from __future__ import annotations

import json
from pathlib import Path

from app_kit.inputs import LIMITS
from harness import BOT, CLOSED, OPEN, OWEN, PRIYA, TARGET, ToolSpec

PEOPLE = {
    TARGET: {"name": "Agent Smith", "email": "agent@example.com", "user_type": "Human"},
    PRIYA: {"name": "Priya Rao", "email": "priya@example.com", "user_type": "Human"},
    OWEN: {"name": "Owen Lee", "email": "owen@example.com", "user_type": "Human"},
    BOT: {"name": "Newswire", "email": "newswire@world.example", "user_type": "Bot"},
}
POSTS = {OPEN: f"{OPEN}/p1/p1", CLOSED: f"{CLOSED}/c1/c1"}  # the item in each space; the agent wrote the open one
WHEN = "Monday, March 02, 2025 at 09:00:00 AM UTC"
USER_FILES = "Users"


def _message(space: str, text: str, who: str) -> dict:
    topic = POSTS[space].split("/")[1]
    return {"creator": PEOPLE[who], "created_date": WHEN, "text": text, "topic_id": topic, "message_id": POSTS[space]}


class ChatAdapter:
    app = "chat"
    soft_delete = True

    def env(self, root: Path) -> dict[str, str]:
        return {"APP_CHAT_DATA_ROOT": str(root)}

    def seed(self, root: Path) -> None:
        (root / "identities.json").write_text(json.dumps(PEOPLE))
        spaces = {
            OPEN: ([TARGET, PRIYA], _message(OPEN, "Open-space hello", TARGET)),
            CLOSED: ([PRIYA], _message(CLOSED, "Closed-space secret", PRIYA)),
        }
        for space, (members, message) in spaces.items():
            folder = root / "Groups" / space
            folder.mkdir(parents=True)
            info = {"name": f"#{space}", "kind": "channel", "members": [PEOPLE[m] for m in members]}
            (folder / "group_info.json").write_text(json.dumps(info))
            (folder / "messages.json").write_text(json.dumps({"messages": [message]}))
        user = root / USER_FILES / "User 1"
        user.mkdir(parents=True)
        (user / "user_info.json").write_text(json.dumps({"user": PEOPLE[PRIYA]}))

    def stored_text(self, root: Path, space: str) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in sorted((root / "Groups" / space).glob("*.json")))

    def break_writes(self, monkeypatch) -> None:
        import utils.storage

        def failing(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr(utils.storage, "write_json", failing)

    def reads_as_deleted(self, h, deleted: dict) -> bool:
        data = h.call(
            "get_thread_replies",
            {"request": {"channel_id": deleted["request"]["channel_id"], "post_id": deleted["request"]["post_id"]}},
        ).data
        return bool(data and data["root_post"]["is_deleted"])

    def tools(self) -> list[ToolSpec]:
        return TOOLS


def _channel(space: str) -> dict:
    return {"channel_id": space}


def _post(space: str) -> dict:
    return {**_channel(space), "post_id": POSTS[space]}


CHANNEL, POST = "request.channel_id", "request.post_id"

# What each tool does not do yet, by case.
STALE = "no expected_version yet; it comes with explicit patches"
LOOKUP = "a channel that is missing and one spelled another way are refused in different words; ids get one lookup when chat keeps its data in a store"
EMPTY_NAME = (
    "new_name is required, so a rename that names nothing is refused for the missing field, not as 'nothing to change'"
)


TOOLS = [
    ToolSpec("list_channels", "list", valid=lambda s: {"request": {}}),
    ToolSpec("get_channel_history", "read", valid=lambda s: {"request": _channel(s)}, space_field=CHANNEL),
    ToolSpec("get_thread_replies", "read", valid=lambda s: {"request": _post(s)}, id_field=POST, space_field=CHANNEL),
    ToolSpec(
        "post_message",
        "create",
        valid=lambda s: {"request": {**_channel(s), "message": "Hello"}},
        space_field=CHANNEL,
        text_fields=["request.message"],
        nonblank_fields=["request.message"],
        capped_fields={"request.message": LIMITS.text},
    ),
    ToolSpec(
        "reply_to_thread",
        "create",
        valid=lambda s: {"request": {**_post(s), "message": "A reply"}},
        id_field=POST,
        space_field=CHANNEL,
        text_fields=["request.message"],
        nonblank_fields=["request.message"],
        capped_fields={"request.message": LIMITS.text},
    ),
    ToolSpec(
        "add_reaction",
        "act",
        valid=lambda s: {"request": {**_post(s), "emoji_name": "🎉"}},
        id_field=POST,
        space_field=CHANNEL,
        nonblank_fields=["request.emoji_name"],
        known_gaps={"C4d": LOOKUP},
    ),
    ToolSpec(
        "delete_post",
        "delete",
        valid=lambda s: {"request": _post(s)},
        id_field=POST,
        space_field=CHANNEL,
        owner_only=True,
        known_gaps={"C4d": LOOKUP},
    ),
    ToolSpec(
        "rename_channel",
        "update",
        valid=lambda s: {"request": {**_channel(s), "new_name": "ops-room"}},
        space_field=CHANNEL,
        patch_fields=["request.new_name"],
        known_gaps={"C4d": LOOKUP, "C9c": STALE, "C12": EMPTY_NAME},
    ),
    ToolSpec("get_users", "list", valid=lambda s: {"request": {}}),
    ToolSpec(
        "get_user_profile",
        "read",
        valid=lambda s: {"request": {"account": PEOPLE[PRIYA]["email"]}},
        id_field="request.account",
    ),
]

ADAPTER = ChatAdapter()
