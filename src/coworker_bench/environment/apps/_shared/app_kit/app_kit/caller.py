"""Who is calling: the `caller_actor_id` stamp the coordinator adds to a call, bound for that call.

`CallerMiddleware` takes the stamp off the arguments before validation; a tool reads `current_actor_id()`. A call with no usable stamp, or one naming an actor `known` rejects, is refused `no_caller`. `enforce=False` serves unstamped calls for a server run on its own, and `in_cast` is a `known` that reads the world's cast from the compiled mount table.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, override

from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from world_contract.caller import CALLER_ARG, is_world_actor
from world_contract.ids import InvalidId, check_id

from .tool import Refusal, refusal_result

if TYPE_CHECKING:
    from fastmcp.tools.tool import ToolResult
    from mcp.types import CallToolRequestParams

__all__ = [
    "CALLER_ARG",
    "CallerMiddleware",
    "calling_as",
    "current_actor_id",
    "in_cast",
    "is_world_actor",
    "require_actor_id",
]

# The compiled per-actor mount table (compiler/fs_tenancy.py) has one entry for every actor in the
# world: the target agent, the coordinator and each coworker. `ACTOR_FS_TENANCY` names it for the file
# apps; any other app finds it where the world's boot lays it down, under its app-data root. The
# default must equal `ACTOR_FS_TENANCY_PATH` in compiler/apps.py.
CAST_TABLE_ENV = "ACTOR_FS_TENANCY"
DEFAULT_CAST_TABLE = "/.apps_data/.coordinator/fs_tenancy.json"


_actor: ContextVar[str | None] = ContextVar("app_kit_caller_actor_id", default=None)


def _cast_table() -> Path:
    if path := os.environ.get(CAST_TABLE_ENV):
        return Path(path)
    if root := os.environ.get("APP_APPS_DATA_ROOT"):
        return Path(root) / ".coordinator" / "fs_tenancy.json"
    return Path(DEFAULT_CAST_TABLE)


def in_cast(actor_id: str) -> bool:
    """Is `actor_id` someone in this world: an actor the compiled mount table lists? With no table
    (a server run on its own, outside a world) everyone is, as chat and mail know everyone when they
    have no directory."""
    try:
        table = json.loads(_cast_table().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return not isinstance(table, dict) or not table or actor_id in table


def current_actor_id() -> str | None:
    """The actor id bound for this call, or None when the call carries none."""
    return _actor.get()


def require_actor_id() -> str:
    """The actor id bound for this call, or a `no_caller` refusal."""
    if (actor_id := _actor.get()) is None:
        raise Refusal("no_caller", "This call does not say who is making it.")
    return actor_id


@contextlib.contextmanager
def calling_as(actor_id: str | None) -> Iterator[None]:
    """Bind `actor_id` as the caller inside the block."""
    token = _actor.set(actor_id)
    try:
        yield
    finally:
        _actor.reset(token)


class CallerMiddleware(Middleware):
    """Pops `caller_actor_id` from a call's arguments and makes it the caller for that call.

    `known(actor_id)` says whether the app knows the person; an unknown one is refused `no_caller`,
    with `unknown` (its `{actor_id}` filled in) as the message. An app whose `known` leaves out real
    people, such as mail for a coworker with no mailbox, says so in its own words."""

    def __init__(
        self,
        *,
        enforce: bool = True,
        known: Callable[[str], bool] | None = None,
        unknown: str = "{actor_id} is not anyone in this workplace.",
    ) -> None:
        super().__init__()
        self.enforce = enforce
        self.known = known
        self.unknown = unknown

    @override
    async def on_call_tool(
        self,
        context: MiddlewareContext[CallToolRequestParams],
        call_next: CallNext[CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        arguments = context.message.arguments
        stamp = arguments.pop(CALLER_ARG, None) if isinstance(arguments, dict) else None
        actor_id = None
        if isinstance(stamp, str) and stamp.strip():
            try:
                actor_id = check_id(stamp, CALLER_ARG)
            except InvalidId as bad:
                return refusal_result("invalid_input", bad.message, bad.field)
        if actor_id is None and self.enforce:
            return refusal_result("no_caller", "This call does not say who is making it.")
        if (
            actor_id is not None
            and self.known is not None
            and not is_world_actor(actor_id)
            and not self.known(actor_id)
        ):
            return refusal_result("no_caller", self.unknown.format(actor_id=actor_id))
        with calling_as(actor_id):
            return await call_next(context)
