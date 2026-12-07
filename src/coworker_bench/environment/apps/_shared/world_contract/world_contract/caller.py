"""Who is calling an app, as the world and the apps agree on it.

The coordinator stamps the caller's actor id as the argument `CALLER_ARG` on every call to a server in `STAMPED_SERVERS`; no tool declares it and `app_kit.caller.CallerMiddleware` removes it. The file apps read the caller from the `Authorization: Bearer <actor_id>` header instead.
"""

from __future__ import annotations

CALLER_ARG = "caller_actor_id"
# The world's own id. An event the world plays from a named source acts as `coordinator__<source>`.
WORLD_ACTOR = "coordinator"
# The servers whose every call carries the stamp, by the name the gateway serves them under.
STAMPED_SERVERS = ("chat_server", "calendar_server", "mail_server", "code_execution_server")


def is_world_actor(actor_id: str | None) -> bool:
    """The world acting on itself: the coordinator, or one of its event sources."""
    return actor_id == WORLD_ACTOR or (actor_id or "").startswith(f"{WORLD_ACTOR}__")


def is_stamped(tool_name: str) -> bool:
    """Does a call to this gateway tool name carry the caller stamp?"""
    return any(tool_name.startswith(f"{server}_") for server in STAMPED_SERVERS)
