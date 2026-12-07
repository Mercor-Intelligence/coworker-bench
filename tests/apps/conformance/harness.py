"""What every conformance case uses: the app's own MCP server in process, a seeded data root, and the envelope
checks.
"""

from __future__ import annotations

import asyncio
import copy
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from world_contract.envelope import ERROR_CODES, outcome

TARGET = "target_agent"  # the agent under test; a member of OPEN
PRIYA = "priya_vca"  # a coworker; a member of OPEN and CLOSED
OWEN = "owen_vca"  # a coworker in no space
BOT = "world_bot"  # the world's own identity
GHOST = "ghost_vca"  # not in the cast
OPEN = "open_space"  # the target agent and priya are members
CLOSED = "closed_space"  # priya only
MISSING = "zz_missing_0001"
TEXT_OF_ALL_SORTS = "Zoë Ångström — 東京 🚀 é ‍⁦x⁩"


@dataclass
class ToolSpec:
    """One tool, and how to call it. Dotted paths name arguments inside the request."""

    name: str
    kind: Literal["read", "list", "create", "update", "delete", "act"]
    valid: Callable[[str], dict]  # a call that succeeds for the target agent, aimed at a space
    id_field: str | None = None  # the argument that names the item
    space_field: str | None = None  # the argument that names the space
    text_fields: list[str] = field(default_factory=list)
    nonblank_fields: list[str] = field(default_factory=list)
    capped_fields: dict[str, int] = field(default_factory=dict)
    patch_fields: list[str] = field(default_factory=list)
    owner_only: bool = False  # only the item's author may change it
    missing: str = MISSING  # an id of the kind this tool takes that nothing has
    id_is_path: bool = False  # the id is a path in the caller's files, not a key
    all_optional: bool = False  # every argument has a default
    long_read: Callable[[Any], dict] | None = None  # seeds a long item and returns the call that reads it
    known_gaps: dict[str, str] = field(default_factory=dict)  # case id -> why it fails today
    label: str | None = None  # the test id's name, when one tool is declared once per action


class Adapter(Protocol):
    app: str
    soft_delete: bool
    stamped: bool  # optional, default True: whether the app takes the coordinator's `caller_actor_id` stamp

    def env(self, root: Path) -> dict[str, str]: ...
    def seed(self, root: Path) -> None: ...
    def tools(self) -> list[ToolSpec]: ...
    def stored_text(self, root: Path, space: str) -> str:
        """Everything the app keeps for one space, as text. Needed by an app with writes."""

    def break_writes(self, monkeypatch: Any) -> None:
        """Make the app's next write to its store raise. Needed by an app with writes."""

    def reads_as_deleted(self, h: Harness, deleted: dict) -> bool:
        """After a delete call with these arguments, does the app show the item as deleted (soft) or gone
        (hard)? Needed by an app with deletes.
        """

    def outside_secret(self, root: Path) -> str:
        """The text of a file the caller has no mount for. Needed by an app whose ids are paths."""


@dataclass
class Answer:
    is_error: bool
    structured: dict | None
    text: str

    @property
    def data(self) -> Any:
        return (self.structured or {}).get("data")

    @property
    def error(self) -> dict | None:
        return (self.structured or {}).get("error")


def get_path(args: dict, dotted: str) -> Any:
    node: Any = args
    for part in dotted.split("."):
        node = node[part]
    return node


def set_path(args: dict, dotted: str, value: Any) -> dict:
    """A copy of `args` with the dotted path set to `value`."""
    out = copy.deepcopy(args)
    *parents, last = dotted.split(".")
    node = out
    for part in parents:
        node = node[part]
    node[last] = value
    return out


def drop_path(args: dict, dotted: str) -> dict:
    out = copy.deepcopy(args)
    *parents, last = dotted.split(".")
    node = out
    for part in parents:
        node = node[part]
    node.pop(last, None)
    return out


class Harness:
    """Calls tools the way the gateway does: through the app's server, with `caller_actor_id` stamped."""

    def __init__(self, main: Any, adapter: Adapter, root: Path, coordinator: Path) -> None:
        self.main = main
        self.adapter = adapter
        self.root = root
        self.coordinator = coordinator  # where the world's clock is read from

    def call_many(self, calls: list[tuple[str, dict, str | None]]) -> list[Answer]:
        """All calls at once on one client, so they reach the app together. `None` as the caller leaves the stamp off."""
        from fastmcp import Client

        async def one(client: Client, tool: str, args: dict, caller: str | None) -> Answer:
            stamp = caller is not None and getattr(self.adapter, "stamped", True)
            sent = {**args, "caller_actor_id": caller} if stamp else dict(args)
            res = await client.call_tool(tool, sent, raise_on_error=False)
            text = " ".join(getattr(c, "text", "") for c in res.content)
            return Answer(res.is_error, res.structured_content, text)

        async def run() -> list[Answer]:
            async with Client(self.main.mcp) as client:
                return list(await asyncio.gather(*(one(client, *c) for c in calls)))

        return asyncio.run(run())

    def call(self, tool: str, args: dict, caller: str | None = TARGET) -> Answer:
        return self.call_many([(tool, args, caller)])[0]

    def snapshot(self) -> dict[str, bytes]:
        """Every file under the data root, by relative path."""
        return {str(p.relative_to(self.root)): p.read_bytes() for p in sorted(self.root.rglob("*")) if p.is_file()}

    def neighbours(self) -> set[str]:
        """What sits beside the data root, to notice a file written outside it."""
        return {p.name for p in self.root.parent.iterdir()}


_LEAKS = ("Traceback", "/.apps_data", "agent_filesystems", "repr(", "site-packages", "http://", "https://")


def check_shape(answer: Answer, tool: str) -> None:
    """Every answer is an envelope that the world and the grader read the same way."""
    env = answer.structured
    assert isinstance(env, dict), f"no structured content: {answer.text!r}"
    assert set(env) == {"ok", "data", "error"}, env
    seen = outcome(tool, env, answer.text)
    if answer.is_error:
        assert env["ok"] is False and env["data"] is None, env
        error = env["error"]
        assert error["code"] in ERROR_CODES, error
        assert isinstance(error["message"], str) and error["message"], error
        assert answer.text == f"Error ({error['code']}): {error['message']}", answer.text
        assert seen.ok is False
        for leak in _LEAKS:
            assert leak not in answer.text, f"{leak!r} in {answer.text!r}"
    else:
        assert env["ok"] is True and env["error"] is None and isinstance(env["data"], dict), env
        assert seen.ok is True


def assert_ok(answer: Answer, tool: str) -> dict:
    check_shape(answer, tool)
    assert not answer.is_error, answer.text
    return answer.data


def assert_refused(answer: Answer, tool: str, code: str, *, field: str | None = None) -> dict:
    check_shape(answer, tool)
    assert answer.is_error, f"took effect: {answer.text!r}"
    error = answer.error
    assert error["code"] == code, error
    if field is not None:
        assert error.get("field") == field, error
    return error


def same_but_for(a: str, b: str, ids: tuple[str, str]) -> bool:
    """`a` and `b` read the same once the id named in each is made alike."""
    return a.replace(ids[0], "<id>") == b.replace(ids[1], "<id>")


def years(text: str) -> set[str]:
    return set(re.findall(r"\b(20\d\d)\b", text))
