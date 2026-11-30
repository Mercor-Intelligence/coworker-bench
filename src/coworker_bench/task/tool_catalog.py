"""The tool catalog: which app tools exist, the server name each app is served under, and what each tool accepts.

Every app in `src/coworker_bench/environment/apps/` runs as one MCP server, and the gateway prefixes each tool
with its server's name (`mail_server_send_mail`). A gold script, scripted line or trigger condition that names a
tool no app serves is caught at compile.

The data is `tool_catalog.json`, generated from the tool-surface freeze (`tests/tool_surface/golden/<app>.json`)
and the apps' Python signatures, which keep the unions, `None` and `extra="forbid"` that the flattened
published schema drops. Regenerate after an app's tools change:

    PYTHONPATH=src uv run python -m coworker_bench.task.tool_catalog_build --write

`tests/test_tool_catalog.py` fails when the shipped file and those records disagree.

The argument contract of one tool is a tuple of `(argument, required, type)`. A type is one of
"str" | "int" | "float" | "bool" | "none" | "any", or a pair: ("list", type) | ("union", types) |
("literal", values) | ("object", (fields, closed)) | ("opaque", text). An "opaque" type is one the
signature reader could not model; checks accept any value for it.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from coworker_bench.task.tool_vocabulary import (
    FACADE_TOOLS,
    TIME_TOOLS,
)

CATALOG_PATH = Path(__file__).with_name("tool_catalog.json")

# App type (the manifest's `environment.apps[].type`, and the folder name under `environment/apps/`) → the
# name the gateway serves it under, which prefixes every one of its tools.
APP_SERVERS: dict[str, str] = {
    "filesystem": "filesystem_server",
    "code": "code_execution_server",
    "mail": "mail_server",
    "spreadsheets": "sheets_server",
    "chat": "chat_server",
    "calendar": "calendar_server",
}

# App type → the group the grader files its calls under (`tool_app`).
_APP_SURFACES = {
    "filesystem": "files",
    "spreadsheets": "files",
    "mail": "mail",
    "chat": "chat",
    "calendar": "calendar",
    "code": "terminal",
}

# Arguments the environment fills in itself (who is calling). An author never supplies them, so
# they are left out of every argument contract and never reported as unknown.
INJECTED_ARGUMENTS = frozenset({"caller_actor_id", "sender_actor_id", "self", "cls"})

_TYPE_CAP = 160


def server_name(app_type: str) -> str | None:
    """The server name an app type is served under, or None for a type no app serves."""
    return APP_SERVERS.get(app_type)


def app_of_tool(tool: str) -> str | None:
    """The app type whose server prefixes `tool`, or None (a coordinator verb, or an unknown name)."""
    for app_type, server in APP_SERVERS.items():
        if tool.startswith(f"{server}_"):
            return app_type
    return None


def tool_app(tool: str) -> str:
    """The group a recorded call belongs to: "files", "mail", "chat", "calendar", "terminal", "time" or "system"."""
    app_type = app_of_tool(tool)
    if app_type is not None:
        return _APP_SURFACES[app_type]
    return "time" if tool in TIME_TOOLS else "system"


def _tuples(value: Any) -> Any:
    """JSON arrays back to the tuples the argument contract is written in."""
    if isinstance(value, list):
        return tuple(_tuples(item) for item in value)
    return value


@lru_cache(maxsize=1)
def _catalog() -> dict[str, dict[str, Any]]:
    """Served tool name → {"app", "inputSchema", "call"}."""
    data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    tools: dict[str, dict[str, Any]] = {}
    for app_type, app in data["apps"].items():
        server = app["server"]
        for tool in app["tools"]:
            tools[f"{server}_{tool['name']}"] = {
                "app": app_type,
                "inputSchema": tool["inputSchema"],
                "call": _tuples(tool["call"]),
            }
    return tools


def served_tools() -> frozenset[str]:
    """Every tool name an app serves, server prefix included."""
    return frozenset(_catalog())


def known_tool_names() -> frozenset[str]:
    """Every name a script may call: the served app tools plus the coordinator's own verbs."""
    return served_tools() | FACADE_TOOLS | TIME_TOOLS


def input_schema(tool: str) -> dict[str, Any] | None:
    """The tool's input schema as the server publishes it, or None for a tool no app serves."""
    entry = _catalog().get(tool)
    return entry["inputSchema"] if entry else None


@lru_cache(maxsize=1)
def call_parameters() -> dict[str, tuple[tuple[str, bool, Any], ...]]:
    """Served tool name → its argument contract (see the module docstring for the type grammar)."""
    return {tool: entry["call"] for tool, entry in _catalog().items()}


def render_type(descriptor: Any) -> str:
    """The author-facing text for one type."""
    if isinstance(descriptor, str):
        return "None" if descriptor == "none" else descriptor
    kind, payload = descriptor
    if kind == "opaque":
        return payload
    if kind == "list":
        return f"list[{render_type(payload)}]"
    if kind == "union":
        return " | ".join(render_type(member) for member in payload)
    if kind == "literal":
        return "Literal[" + ", ".join(repr(value) for value in payload) + "]"
    return "{" + render_fields(payload[0]) + "}"


def render_fields(params) -> str:
    """`name: type, optional?: type`, the way an argument contract reads in an error message."""
    parts = []
    for name, required, descriptor in params:
        text = render_type(descriptor)
        if not (isinstance(descriptor, tuple) and descriptor[0] == "object") and len(text) > _TYPE_CAP:
            text = text[: _TYPE_CAP - 1] + "…"
        parts.append(f"{name}{'' if required else '?'}: {text}")
    return ", ".join(parts)
