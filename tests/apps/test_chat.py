"""Chat under concurrent callers: every acknowledged post is kept, and a channel name stays unique."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

pytest.importorskip("loguru")
from app_kit.caller import calling_as

CHAT = Path(__file__).resolve().parents[2] / "src" / "coworker_bench" / "environment" / "apps" / "chat"
sys.path.insert(0, str(CHAT))
# Chat reads its data folder once, at import, so every test shares one folder and resets it.
ROOT = Path(tempfile.mkdtemp(prefix="chat-test-"))
os.environ["APP_CHAT_DATA_ROOT"] = str(ROOT)
os.environ["COORDINATOR_ROOT"] = str(ROOT / "no-coordinator")


@pytest.fixture
def channels():
    shutil.rmtree(ROOT)
    ROOT.mkdir()
    tmp_path = ROOT
    for space, name in (("Space ABC", "#general"), ("Space DEF", "#random")):
        group = tmp_path / "Groups" / space
        group.mkdir(parents=True)
        (group / "group_info.json").write_text(
            json.dumps({"name": name, "kind": "channel", "members": [{"name": "A", "email": "a@x.com"}]})
        )
        (group / "messages.json").write_text(json.dumps({"messages": []}))
    (tmp_path / "identities.json").write_text(
        json.dumps(
            {m: {"name": m.upper(), "email": f"{m}@x.com"} for m in "abc"}
            | {"coordinator__it_desk": {"name": "IT Desk", "email": "it_desk@x.com", "user_type": "Bot"}}
        )
    )
    from loguru import logger

    logger.remove()
    return tmp_path / "Groups"


def test_posts_sent_at_the_same_moment_are_all_kept(channels, monkeypatch):
    """Posts sent at the same moment must all be kept. Of 200 posts at once, with someone reading the channel,
    all 200 must be stored and acknowledged.
    """
    import time

    import tools.post_message as posting
    from models.requests import GetChannelHistoryRequest, PostMessageRequest
    from tools.get_channel_history import get_channel_history
    from tools.post_message import post_message

    # A slow disk: each read takes a moment, so posts that start together read the same channel.
    real_load = posting.load_json
    monkeypatch.setattr(posting, "load_json", lambda *a: (time.sleep(0.01), real_load(*a))[1])

    async def reader():
        with calling_as("a"):
            for _ in range(200):
                await get_channel_history(GetChannelHistoryRequest(channel_id="Space ABC", limit=5))

    # Both posters are members: a non-member's post is refused.
    _seed(channels, "Space ABC", ["a", "b"], [])

    async def post(i):
        with calling_as("ab"[i % 2]):
            return await post_message(PostMessageRequest(channel_id="Space ABC", message=f"m{i}"))

    async def run():
        return (await asyncio.gather(*(post(i) for i in range(200)), reader()))[:-1]

    results = asyncio.run(run())
    assert [r for r in results if r.is_error] == []
    stored = json.loads((channels / "Space ABC" / "messages.json").read_text())["messages"]
    assert sorted(m["text"] for m in stored) == sorted(f"m{i}" for i in range(200))


def test_two_channels_renamed_to_one_name_at_once_keep_names_unique(channels, monkeypatch):
    import time

    import tools.rename_channel as renaming
    from models.requests import RenameChannelRequest
    from tools.rename_channel import rename_channel

    real_load = renaming.load_json
    monkeypatch.setattr(renaming, "load_json", lambda *a: (time.sleep(0.01), real_load(*a))[1])

    async def rename(space):
        with calling_as("a"):
            return await rename_channel(RenameChannelRequest(channel_id=space, new_name="ops"))

    async def run():
        return await asyncio.gather(rename("Space ABC"), rename("Space DEF"))

    results = asyncio.run(run())
    assert sum(r.is_error for r in results) == 1, results
    names = [json.loads((channels / s / "group_info.json").read_text())["name"] for s in ("Space ABC", "Space DEF")]
    assert sorted(names).count("#ops") == 1


def test_no_temporary_file_is_left_beside_the_store(channels):
    from models.requests import PostMessageRequest
    from tools.post_message import post_message

    with calling_as("a"):
        asyncio.run(post_message(PostMessageRequest(channel_id="Space ABC", message="hi")))
    assert sorted(os.listdir(channels / "Space ABC")) == ["group_info.json", "messages.json"]


class _Answer:
    def __init__(self, result):
        self.is_error = result.is_error
        self.content = result.content
        self.envelope = result.structured_content or {}
        self.structured_content = self.envelope.get("data") if not result.is_error else self.envelope
        self.code = (self.envelope.get("error") or {}).get("code")


def _call(tool: str, request: dict, caller: str | None = "a"):
    from fastmcp import Client
    from main import mcp

    arguments = {"request": request} | ({"caller_actor_id": caller} if caller else {})

    async def go():
        async with Client(mcp) as client:
            return await client.call_tool(tool, arguments, raise_on_error=False)

    return _Answer(asyncio.run(go()))


def _text(result) -> str:
    return " ".join(getattr(c, "text", "") for c in result.content)


def _seed(channels: Path, space: str, members: list[str], messages: list[dict], kind: str = "channel"):
    group = channels / space
    group.mkdir(parents=True, exist_ok=True)
    (group / "group_info.json").write_text(
        json.dumps(
            {"name": space, "kind": kind, "members": [{"name": m.upper(), "email": f"{m}@x.com"} for m in members]}
        )
    )
    (group / "messages.json").write_text(json.dumps({"messages": messages}))


def _post(
    text: str, topic: str, suffix: str, author: str = "b", when: str = "Monday, March 02, 2026 at 09:00:00 AM UTC"
):
    return {
        "creator": {"name": author.upper(), "email": f"{author}@x.com"},
        "created_date": when,
        "text": text,
        "topic_id": topic,
        "message_id": f"x/{topic}/{suffix}",
    }


@pytest.fixture
def dm(channels):
    """A DM between b and c, which a is not part of."""
    _seed(channels, "dm_bc", ["b", "c"], [_post("salary talk", "t1", "t1")], kind="dm")
    return channels


def test_a_dm_is_hidden_from_someone_outside_it(dm):
    """A DM must be hidden from someone outside it. That caller must not be able to list, read or open threads
    in it.
    """
    listed = _call("list_channels", {}, caller="a").structured_content
    assert [g["id"] for g in listed["groups"]] == ["Space ABC", "Space DEF"]
    history = _call("get_channel_history", {"channel_id": "dm_bc"}, caller="a")
    assert history.is_error and "Group dm_bc not found" in _text(history)
    thread = _call("get_thread_replies", {"channel_id": "dm_bc", "post_id": "t1"}, caller="a")
    assert thread.is_error and "Group dm_bc not found" in _text(thread)


def test_a_dm_is_readable_by_its_members(dm):
    listed = _call("list_channels", {}, caller="b").structured_content
    assert [g["id"] for g in listed["groups"]] == ["dm_bc"]
    history = _call("get_channel_history", {"channel_id": "dm_bc"}, caller="b").structured_content
    assert [m["text"] for m in history["messages"]] == ["salary talk"]


def test_a_call_with_no_stamp_or_a_stranger_s_is_no_caller(dm):
    for caller in (None, "ghost"):
        refused = _call("list_channels", {}, caller=caller)
        assert refused.is_error and refused.code == "no_caller", _text(refused)


def test_thread_replies_come_back_in_time_order(channels):
    """Thread replies must come back in time order, not sorted by the display string: 11:59 AM before 01:00 PM,
    and Monday before Tuesday.
    """
    day = "Monday, March 02, 2026"
    _seed(
        channels,
        "Space T",
        ["a"],
        [
            _post("root", "t1", "t1", when=f"{day} at 09:00:00 AM UTC"),
            _post("first reply (11:59 AM)", "t1", "r1", when=f"{day} at 11:59:00 AM UTC"),
            _post("second reply (1:00 PM)", "t1", "r2", when=f"{day} at 01:00:00 PM UTC"),
            _post("third reply (next day)", "t1", "r3", when="Tuesday, March 03, 2026 at 08:00:00 AM UTC"),
        ],
    )
    replies = _call("get_thread_replies", {"channel_id": "Space T", "post_id": "t1"}).structured_content
    assert [p["text"] for p in replies["posts"]] == [
        "first reply (11:59 AM)",
        "second reply (1:00 PM)",
        "third reply (next day)",
    ]


def test_thread_order_reads_the_clock_offset(channels):
    day = "Monday, March 02, 2026"
    _seed(
        channels,
        "Space T",
        ["a"],
        [
            _post("root", "t1", "t1", when=f"{day} at 01:00:00 AM UTC"),
            _post("later", "t1", "r1", when=f"{day} at 06:00:00 AM UTC"),
            _post("earlier", "t1", "r2", when=f"{day} at 10:00:00 AM UTC+05:00"),
        ],
    )
    replies = _call("get_thread_replies", {"channel_id": "Space T", "post_id": "t1"}).structured_content
    assert [p["text"] for p in replies["posts"]] == ["earlier", "later"]


def test_each_caller_reacts_as_themselves(channels):
    """Each caller must react as themselves. A second person reacting with the same emoji must not be told they
    already reacted.
    """
    _seed(channels, "Space R", ["a", "b"], [_post("ship it?", "t1", "t1")])
    first = _call("add_reaction", {"channel_id": "Space R", "post_id": "x/t1/t1", "emoji_name": "👍"}, caller="b")
    second = _call("add_reaction", {"channel_id": "Space R", "post_id": "x/t1/t1", "emoji_name": "👍"}, caller="a")
    assert not first.is_error and not second.is_error, _text(second)
    assert second.structured_content["user_id"] == "a@x.com"
    stored = json.loads((channels / "Space R" / "messages.json").read_text())["messages"][0]
    assert stored["reactions"][0]["reactor_emails"] == ["b@x.com", "a@x.com"]
    again = _call("add_reaction", {"channel_id": "Space R", "post_id": "x/t1/t1", "emoji_name": "👍"}, caller="a")
    assert not again.is_error and again.structured_content["changed"] is False
    stored = json.loads((channels / "Space R" / "messages.json").read_text())["messages"][0]
    assert stored["reactions"][0]["reactor_emails"] == ["b@x.com", "a@x.com"]


def test_a_deleted_post_takes_no_replies_or_reactions(channels):
    _seed(channels, "Space D", ["a", "b"], [_post("oops", "t1", "t1", author="a")])
    deleted = _call("delete_post", {"channel_id": "Space D", "post_id": "x/t1/t1"})
    assert not deleted.is_error, _text(deleted)
    reply = _call("reply_to_thread", {"channel_id": "Space D", "post_id": "x/t1/t1", "message": "re"})
    react = _call("add_reaction", {"channel_id": "Space D", "post_id": "x/t1/t1", "emoji_name": "👍"})
    assert reply.is_error and "has been deleted" in _text(reply)
    assert react.is_error and "has been deleted" in _text(react)
    stored = json.loads((channels / "Space D" / "messages.json").read_text())["messages"]
    assert len(stored) == 1 and stored[0]["reactions"] == []


def test_a_topic_addresses_its_newest_live_post(channels):
    _seed(channels, "Space D", ["a", "b"], [_post("root", "t1", "t1"), _post("reply", "t1", "r1", author="a")])
    _call("delete_post", {"channel_id": "Space D", "post_id": "x/t1/r1"})
    react = _call("add_reaction", {"channel_id": "Space D", "topic_id": "t1", "emoji_name": "👍"})
    assert not react.is_error, _text(react)
    assert react.structured_content["id"] == "x/t1/t1"


def test_you_cannot_delete_someone_elses_post(channels):
    _seed(channels, "Space D", ["a", "b"], [_post("b's news", "t1", "t1", author="b")])
    refused = _call("delete_post", {"channel_id": "Space D", "post_id": "x/t1/t1"}, caller="a")
    assert refused.is_error and "posted by someone else" in _text(refused)
    stored = json.loads((channels / "Space D" / "messages.json").read_text())["messages"][0]
    assert stored["text"] == "b's news" and stored.get("message_state") is None


def test_a_delete_records_who_deleted(channels):
    _seed(channels, "Space D", ["a", "b"], [_post("b's draft", "t1", "t1", author="b")])
    assert not _call("delete_post", {"channel_id": "Space D", "post_id": "x/t1/t1"}, caller="b").is_error
    stored = json.loads((channels / "Space D" / "messages.json").read_text())["messages"][0]
    assert stored["deletion_metadata"] == {"deletion_type": "CREATOR", "deleted_by": "b@x.com"}


def test_a_rename_whose_notice_cannot_be_saved_keeps_the_old_name(channels, monkeypatch):
    """A rename whose notice cannot be saved must keep the old name, so no channel is renamed without a notice."""
    import tools.rename_channel as renaming
    from models.requests import RenameChannelRequest

    real_save = renaming.save_json

    def failing_save(directory, filename, data):
        if filename == "messages.json":
            raise OSError("disk full")
        real_save(directory, filename, data)

    monkeypatch.setattr(renaming, "save_json", failing_save)
    with calling_as("a"):
        failed = asyncio.run(renaming.rename_channel(RenameChannelRequest(channel_id="Space ABC", new_name="ops")))
    assert failed.is_error and failed.structured_content["error"]["code"] == "internal"
    info = json.loads((channels / "Space ABC" / "group_info.json").read_text())
    assert info["name"] == "#general"


def test_a_post_prints_no_diagnostics(channels, capfd):
    posted = _call("post_message", {"channel_id": "Space ABC", "message": "hi"}, caller="a")
    assert not posted.is_error, _text(posted)
    assert "chat-diag" not in capfd.readouterr().err


def test_deleting_a_reply_reports_no_replies_under_it(channels):
    """Deleting a reply must report no replies under it, not its thread's root and its sibling reply."""
    _seed(
        channels,
        "Space D",
        ["a", "b"],
        [_post("root", "t1", "t1"), _post("reply", "t1", "r1"), _post("another", "t1", "r2")],
    )
    reply = _call("delete_post", {"channel_id": "Space D", "post_id": "x/t1/r1"}, caller="b")
    assert not reply.is_error, _text(reply)
    assert reply.structured_content["deleted_replies"] == 0
    root = _call("delete_post", {"channel_id": "Space D", "post_id": "x/t1/t1"}, caller="b")
    assert root.structured_content["deleted_replies"] == 2
    stored = json.loads((channels / "Space D" / "messages.json").read_text())["messages"]
    assert [m["text"] for m in stored] == ["", "", "another"]


def test_someone_outside_a_dm_cannot_post_reply_or_react_in_it(dm):
    """Reads are refused for someone outside a DM, and so must a post, a reply and a reaction: a's attempts in
    b and c's DM must all fail.
    """
    before = (dm / "dm_bc" / "messages.json").read_text()
    post = _call("post_message", {"channel_id": "dm_bc", "message": "hi both"}, caller="a")
    reply = _call("reply_to_thread", {"channel_id": "dm_bc", "post_id": "t1", "message": "saw it"}, caller="a")
    react = _call("add_reaction", {"channel_id": "dm_bc", "post_id": "t1", "emoji_name": "👍"}, caller="a")
    for refused in (post, reply, react):
        assert refused.is_error and "Group dm_bc not found" in _text(refused), _text(refused)
    assert (dm / "dm_bc" / "messages.json").read_text() == before


def test_members_still_post_reply_and_react_in_their_dm(dm):
    post = _call("post_message", {"channel_id": "dm_bc", "message": "hi"}, caller="b")
    reply = _call("reply_to_thread", {"channel_id": "dm_bc", "post_id": "t1", "message": "ok"}, caller="c")
    react = _call("add_reaction", {"channel_id": "dm_bc", "post_id": "t1", "emoji_name": "👍"}, caller="c")
    assert not (post.is_error or reply.is_error or react.is_error), _text(post) + _text(reply) + _text(react)


def test_a_world_event_posts_where_its_source_is_no_member(channels):
    """A world event posts under its `source`, a Bot identity the compiler mints. It is never a member of the
    channel it posts in, so the membership rule does not apply to it.
    """
    posted = _call("post_message", {"channel_id": "Space ABC", "message": "VPN down"}, caller="coordinator__it_desk")
    assert not posted.is_error, _text(posted)


def test_a_sender_cannot_be_named_in_the_request(dm):
    before = (dm / "dm_bc" / "messages.json").read_text()
    post = _call("post_message", {"channel_id": "dm_bc", "message": "hi", "sender_actor_id": "b"}, caller="a")
    reply = _call(
        "reply_to_thread", {"channel_id": "dm_bc", "post_id": "t1", "message": "ok", "sender_actor_id": "b"}, caller="a"
    )
    for refused in (post, reply):
        assert refused.is_error and refused.code == "invalid_input", _text(refused)
    assert (dm / "dm_bc" / "messages.json").read_text() == before


@pytest.mark.parametrize(
    "tool, request_",
    [
        ("post_message", {"channel_id": "Space ABC", "message": "  \n"}),
        ("post_message", {"channel_id": "Space ABC", "message": ""}),
        ("reply_to_thread", {"channel_id": "Space ABC", "topic_id": "t1", "message": " "}),
    ],
)
def test_an_empty_post_or_reply_is_refused(channels, tool, request_):
    """An empty or whitespace-only message must be refused."""
    _seed(channels, "Space ABC", ["a"], [_post("root", "t1", "t1", author="a")])
    refused = _call(tool, request_, caller="a")
    assert refused.is_error and refused.code == "invalid_input", _text(refused)
    assert refused.envelope["error"]["field"] == "request.message"
    assert len(json.loads((channels / "Space ABC" / "messages.json").read_text())["messages"]) == 1


def test_an_empty_emoji_is_refused(channels):
    _seed(channels, "Space ABC", ["a"], [_post("root", "t1", "t1", author="a")])
    refused = _call("add_reaction", {"channel_id": "Space ABC", "post_id": "x/t1/t1", "emoji_name": " "}, caller="a")
    assert refused.is_error and refused.envelope["error"]["field"] == "request.emoji_name", _text(refused)
    assert not json.loads((channels / "Space ABC" / "messages.json").read_text())["messages"][0].get("reactions")


def test_a_post_can_be_deleted_by_its_topic_id(channels):
    """A post must be deletable by its topic id, as reply and react already accept one where a message_id goes."""
    _seed(channels, "Space D", ["a", "b"], [_post("oops", "t1", "t1", author="a"), _post("re", "t1", "r1")])
    deleted = _call("delete_post", {"channel_id": "Space D", "post_id": "t1"}, caller="a")
    assert not deleted.is_error, _text(deleted)
    assert deleted.structured_content["id"] == "x/t1/t1"
    stored = json.loads((channels / "Space D" / "messages.json").read_text())["messages"]
    assert [m.get("message_state") for m in stored] == ["DELETED", None]


@pytest.mark.parametrize("alias", ["dm_bc/", "./dm_bc", "Space ABC/../dm_bc", ".."])
def test_a_channel_id_spelled_another_way_is_not_found(dm, alias):
    """A channel id spelled another way (`dm_bc/`, `./dm_bc`) must be not found. The world matches ids exactly,
    so such a post must not be stored, delivered to anyone or fire a `to: dm_bc` trigger.
    """
    before = (dm / "dm_bc" / "messages.json").read_text()
    calls = [
        ("post_message", {"channel_id": alias, "message": "hi"}),
        ("reply_to_thread", {"channel_id": alias, "post_id": "t1", "message": "ok"}),
        ("add_reaction", {"channel_id": alias, "post_id": "t1", "emoji_name": "👍"}),
        ("delete_post", {"channel_id": alias, "post_id": "x/t1/t1"}),
        ("get_channel_history", {"channel_id": alias}),
        ("get_thread_replies", {"channel_id": alias, "post_id": "t1"}),
        ("rename_channel", {"channel_id": alias, "new_name": "renamed"}),
    ]
    for tool, request in calls:
        refused = _call(tool, request, caller="b")
        assert refused.is_error and f"Group {alias} not found" in _text(refused), (tool, _text(refused))
    assert (dm / "dm_bc" / "messages.json").read_text() == before


def test_a_topic_id_with_a_slash_is_refused(channels):
    """A topic id with a slash must be refused. A stored post would get a message_id of four parts, which
    history never lists.
    """
    refused = _call("post_message", {"channel_id": "Space ABC", "message": "v2", "topic_id": "runs/v2"}, caller="a")
    assert refused.is_error and "must not contain '/'" in _text(refused)
    assert json.loads((channels / "Space ABC" / "messages.json").read_text())["messages"] == []


def test_delete_post_answers_a_non_member_like_the_read_tools(dm):
    """delete_post must answer a non-member like the read tools do, without telling them the DM post exists."""
    refused = _call("delete_post", {"channel_id": "dm_bc", "post_id": "x/t1/t1"}, caller="a")
    assert refused.is_error and "Group dm_bc not found" in _text(refused), _text(refused)
    assert "someone else" not in _text(refused)


def test_a_world_event_reacts_renames_and_deletes_as_its_bot(channels):
    _seed(channels, "Space W", ["a", "b"], [_post("door is stuck", "t1", "t1", author="b")])
    bot = "coordinator__it_desk"
    react = _call("add_reaction", {"channel_id": "Space W", "post_id": "x/t1/t1", "emoji_name": "👀"}, caller=bot)
    rename = _call("rename_channel", {"channel_id": "Space W", "new_name": "doors"}, caller=bot)
    assert not react.is_error and not rename.is_error, _text(react) + _text(rename)
    stored = json.loads((channels / "Space W" / "messages.json").read_text())["messages"]
    assert stored[0]["reactions"][0]["reactor_emails"] == ["it_desk@x.com"]
    assert stored[-1]["creator"]["name"] == "IT Desk"
    assert stored[-1]["text"] == 'IT Desk renamed the channel from "Space W" to "doors"'
    history = _call("get_channel_history", {"channel_id": "Space W"}).structured_content
    assert any(msg["creator_email"] == "it_desk@x.com" for msg in history["messages"])
    deleted = _call("delete_post", {"channel_id": "Space W", "post_id": "x/t1/t1"}, caller=bot)
    assert not deleted.is_error, _text(deleted)
    stored = json.loads((channels / "Space W" / "messages.json").read_text())["messages"]
    assert stored[0]["deletion_metadata"]["deleted_by"] == "it_desk@x.com"


def test_a_caller_with_no_identity_is_never_taken_for_the_agent(channels):
    """A stamped caller with no chat identity (the bare coordinator) must never be taken for the agent. Its
    reaction, rename notice and post must not be recorded under the agent's address.
    """
    _seed(channels, "Space W", ["a", "b"], [_post("door is stuck", "t1", "t1", author="b")])
    before = (channels / "Space W").joinpath("messages.json").read_text()
    calls = [
        ("add_reaction", {"channel_id": "Space W", "post_id": "x/t1/t1", "emoji_name": "👀"}),
        ("rename_channel", {"channel_id": "Space W", "new_name": "doors"}),
        ("post_message", {"channel_id": "Space W", "message": "hi"}),
        ("reply_to_thread", {"channel_id": "Space W", "post_id": "x/t1/t1", "message": "hi"}),
        ("delete_post", {"channel_id": "Space W", "post_id": "x/t1/t1"}),
    ]
    for tool, request in calls:
        refused = _call(tool, request, caller="coordinator")
        assert refused.is_error and "has no chat identity" in _text(refused), (tool, _text(refused))
    assert (channels / "Space W" / "messages.json").read_text() == before
    assert json.loads((channels / "Space W" / "group_info.json").read_text())["name"] == "Space W"


def test_the_directory_lists_the_seeded_cast(channels):
    listing = _call("get_users", {}).structured_content
    assert listing["total_count"] == 4
    assert all("id" not in user for user in listing["users"])
    desk = next(user for user in listing["users"] if user["name"] == "IT Desk")
    assert (desk["email"], desk["first_name"], desk["last_name"], desk["is_bot"]) == (
        "it_desk@x.com",
        "IT",
        "Desk",
        True,
    )
    assert desk["username"] == "it_desk"
    assert next(user for user in listing["users"] if user["username"] == "a")["is_bot"] is False


@pytest.mark.parametrize("key", ["it_desk", "IT_DESK@X.com"])
def test_a_profile_resolves_by_username_or_address(channels, key):
    profile = _call("get_user_profile", {"account": key}).structured_content
    assert "id" not in profile
    assert (profile["name"], profile["username"], profile["email"], profile["first_name"]) == (
        "IT Desk",
        "it_desk",
        "it_desk@x.com",
        "IT",
    )


def test_a_shared_username_requires_a_full_address(channels):
    user = ROOT / "Users" / "different-internal-id"
    user.mkdir(parents=True)
    (user / "user_info.json").write_text(json.dumps({"user": {"name": "Other A", "email": "a@other.test"}}))
    assert _call("get_user_profile", {"account": "a"}).code == "conflict"
    profile = _call("get_user_profile", {"account": "a@other.test"}).structured_content
    assert profile["name"] == "Other A"
    assert _call("get_user_profile", {"account": "different-internal-id"}).code == "not_found"


def test_an_unknown_user_is_not_found(channels):
    refused = _call("get_user_profile", {"account": "nobody@x.com"})
    assert refused.is_error and refused.code == "not_found" and "not found" in _text(refused)


@pytest.mark.parametrize(
    "tool, request_, caller, code, message",
    [
        ("post_message", {"channel_id": "Space Q", "message": "hi"}, "a", "not_found", "Group Space Q not found"),
        (
            "reply_to_thread",
            {"channel_id": "Space Q", "post_id": "x/t1/t1", "message": "hi"},
            "a",
            "not_found",
            "Group Space Q not found",
        ),
        ("get_channel_history", {"channel_id": "Space Q"}, "a", "not_found", "Group Space Q not found"),
        ("get_thread_replies", {"channel_id": "Space D", "post_id": "zz"}, "a", "not_found", "Message zz not found"),
        (
            "post_message",
            {"channel_id": "Space D", "message": "hi"},
            "ghost",
            "no_caller",
            "ghost is not anyone in this workplace.",
        ),
        ("get_user_profile", {"account": "nobody"}, "a", "not_found", "User nobody not found"),
    ],
)
def test_a_refusal_reads_as_its_code_and_message(channels, tool, request_, caller, code, message):
    _seed(channels, "Space D", ["a", "b"], [_post("hello", "t1", "t1", author="a")])
    refused = _call(tool, request_, caller=caller)
    assert refused.is_error and _text(refused) == f"Error ({code}): {message}", _text(refused)
    assert refused.envelope["error"]["message"] == message


@pytest.mark.parametrize(
    "tool, request_",
    [
        ("delete_post", {"channel_id": "Space D", "post_id": "x/t1/t1"}),
        ("add_reaction", {"channel_id": "Space D", "post_id": "x/t2/t2", "emoji_name": "🎉"}),
        ("rename_channel", {"channel_id": "Space D", "new_name": "space-d"}),
    ],
)
def test_a_write_that_finds_it_already_done_changes_nothing(channels, tool, request_):
    reacted = {"emoji": {"unicode": "🎉"}, "reactor_emails": ["a@x.com"]}
    _seed(
        channels,
        "Space D",
        ["a", "b"],
        [
            {**_post("deleted", "t1", "t1", author="a"), "message_state": "DELETED"},
            {**_post("reacted to", "t2", "t2", author="b"), "reactions": [reacted]},
        ],
    )
    (channels / "Space D" / "group_info.json").write_text(
        json.dumps(
            {
                "name": "#space-d",
                "kind": "channel",
                "members": [{"name": "A", "email": "a@x.com"}, {"name": "B", "email": "b@x.com"}],
            }
        )
    )
    before = (channels / "Space D" / "messages.json").read_text()
    answer = _call(tool, request_, caller="a")
    assert not answer.is_error and answer.structured_content["changed"] is False, _text(answer)
    assert (channels / "Space D" / "messages.json").read_text() == before


@pytest.mark.parametrize("creator", [{"name": "Priya"}, None], ids=["no-email", "no-creator"])
def test_a_post_with_no_known_author_is_not_the_callers_to_delete(channels, creator):
    """A seeded post whose author has no address (or no author at all) is not the caller's own post, so a
    member may not delete it.
    """
    post = {**_post("seeded words", "t1", "t1"), "creator": creator}
    _seed(channels, "Space D", ["a", "b"], [post])
    before = (channels / "Space D" / "messages.json").read_text()
    refused = _call("delete_post", {"channel_id": "Space D", "post_id": "x/t1/t1"}, caller="a")
    assert refused.is_error and refused.code == "forbidden", _text(refused)
    assert (channels / "Space D" / "messages.json").read_text() == before


def test_the_world_may_still_delete_a_post_with_no_known_author(channels):
    _seed(channels, "Space W", ["a"], [{**_post("seeded", "t1", "t1"), "creator": {"name": "Priya"}}])
    deleted = _call("delete_post", {"channel_id": "Space W", "post_id": "x/t1/t1"}, caller="coordinator__it_desk")
    assert not deleted.is_error and deleted.structured_content["changed"] is True, _text(deleted)


def test_a_rename_refusal_does_not_say_a_hidden_channel_holds_the_name(channels):
    """The name clash refusal is one text for any clash: it never says that a channel the caller is not in
    exists, or what it is called.
    """
    _seed(channels, "Space A", ["a", "b"], [])
    _seed(channels, "Hidden", ["b", "c"], [])
    (channels / "Hidden" / "group_info.json").write_text(
        json.dumps({"name": "#layoffs-q3", "kind": "channel", "members": [{"name": "B", "email": "b@x.com"}]})
    )
    (channels / "Space B").mkdir()
    (channels / "Space B" / "group_info.json").write_text(
        json.dumps({"name": "#visible", "kind": "channel", "members": [{"name": "A", "email": "a@x.com"}]})
    )
    hidden = _call("rename_channel", {"channel_id": "Space A", "new_name": "layoffs-q3"}, caller="a")
    seen = _call("rename_channel", {"channel_id": "Space A", "new_name": "visible"}, caller="a")
    assert hidden.is_error and seen.is_error
    assert hidden.code == seen.code == "conflict"
    assert hidden.envelope["error"]["message"] == "The name 'layoffs-q3' is not available; choose another name"
    assert "exist" not in _text(hidden) and "channel" not in _text(hidden).lower()


@pytest.mark.parametrize("account", ["../../elsewhere", "../elsewhere", "a/b", ".."])
def test_a_profile_lookup_never_reaches_outside_the_chat_folder(channels, account):
    outside = ROOT.parent / "elsewhere"
    outside.mkdir(exist_ok=True)
    (outside / "user_info.json").write_text(
        json.dumps({"user": {"name": "Not In Chat", "email": "outside@x.com", "user_type": "Human"}})
    )
    refused = _call("get_user_profile", {"account": account}, caller="a")
    assert refused.is_error and refused.code == "not_found", _text(refused)
    assert "outside@x.com" not in _text(refused)


def test_a_profile_linked_out_of_the_chat_folder_is_not_read(channels):
    outside = ROOT.parent / "elsewhere-linked"
    outside.mkdir(exist_ok=True)
    (outside / "user_info.json").write_text(
        json.dumps({"user": {"name": "Not In Chat", "email": "outside@x.com", "user_type": "Human"}})
    )
    (ROOT / "Users").mkdir()
    (ROOT / "Users" / "linked").symlink_to(outside)
    refused = _call("get_user_profile", {"account": "outside@x.com"}, caller="a")
    assert refused.is_error and refused.code == "not_found", _text(refused)


def test_a_reaction_already_there_answers_the_time_it_was_added(channels):
    added = "Monday, March 02, 2026 at 09:30:00 AM UTC"
    stored_reaction = {
        "emoji": {"unicode": "🎉"},
        "reactor_emails": ["a@x.com", "b@x.com"],
        "reacted_at": {"a@x.com": added},
    }
    _seed(channels, "Space R", ["a", "b"], [{**_post("hello", "t1", "t1"), "reactions": [stored_reaction]}])
    again = _call("add_reaction", {"channel_id": "Space R", "post_id": "x/t1/t1", "emoji_name": "🎉"}, caller="a")
    assert not again.is_error and again.structured_content["changed"] is False
    assert again.structured_content["create_at"] == added
    # A reaction seeded with no time of its own answers its post's time, the earliest it can be.
    seeded = _call("add_reaction", {"channel_id": "Space R", "post_id": "x/t1/t1", "emoji_name": "🎉"}, caller="b")
    assert seeded.structured_content["create_at"] == "Monday, March 02, 2026 at 09:00:00 AM UTC"


def test_a_new_reaction_records_when_it_was_added(channels):
    _seed(channels, "Space R", ["a", "b"], [_post("hello", "t1", "t1")])
    first = _call("add_reaction", {"channel_id": "Space R", "post_id": "x/t1/t1", "emoji_name": "👍"}, caller="a")
    again = _call("add_reaction", {"channel_id": "Space R", "post_id": "x/t1/t1", "emoji_name": "👍"}, caller="a")
    assert first.structured_content["changed"] is True and again.structured_content["changed"] is False
    assert again.structured_content["create_at"] == first.structured_content["create_at"]
    stored = json.loads((channels / "Space R" / "messages.json").read_text())["messages"][0]
    assert stored["reactions"][0]["reacted_at"] == {"a@x.com": first.structured_content["create_at"]}
