"""environment.apps → mcp_config.json: one MCP server block per declared app type, plus filesystem and code."""

from __future__ import annotations

from coworker_bench.task.identity import COORDINATOR_ID, TA_ID
from coworker_bench.task.tool_catalog import APP_SERVERS

_BASE = ["filesystem", "code"]

NO_SERVER_TYPES = frozenset({"presentations"})

# In-container path of the mount table; the fs-rooted servers read it via ACTOR_FS_TENANCY and refuse to start without it.
ACTOR_FS_TENANCY_PATH = "/.apps_data/.coordinator/fs_tenancy.json"
# Servers that resolve agent paths through the tenancy mount table. `code` is excluded: its sandbox is a
# shared blocklist, so access is gated per actor instead (`code_allowed_actors`).
_TENANCY_AWARE = {"filesystem", "spreadsheets", "mail"}
# Actors always allowed to run code. The code app's fallback `_DEFAULT_ALLOWED_ACTORS` in
# environment/apps/code/tools/code_exec.py must name the same two.
_CODE_PRIVILEGED = {TA_ID, COORDINATOR_ID}


def code_allowed_actors(task) -> list[str]:
    """Actors permitted to run code: the `code` app's `access` roster plus the target agent and coordinator.
    Emitted as CODE_EXEC_ALLOWED_ACTORS."""
    access: set[str] = set()
    for app in task.environment.apps:
        if app.type == "code":
            access |= set(app.access or [])
    return sorted(_CODE_PRIVILEGED | access)


# The server name comes from APP_SERVERS because it also prefixes every tool name.
_LAUNCH = {
    "filesystem": ("/app/apps/filesystem", {"APP_FS_ROOT": "/filesystem", "MCP_TRANSPORT": "stdio"}),
    "code": ("/app/apps/code", {"SANDBOX_ROOT": "/filesystem", "APP_FS_ROOT": "/filesystem", "MCP_TRANSPORT": "stdio"}),
    "mail": ("/app/apps/mail", {"APP_MAIL_DATA_ROOT": "/.apps_data/mail", "MCP_TRANSPORT": "stdio"}),
    "spreadsheets": ("/app/apps/spreadsheets", {"APP_FS_ROOT": "/filesystem", "MCP_TRANSPORT": "stdio"}),
    "chat": ("/app/apps/chat", {"APP_APPS_DATA_ROOT": "/.apps_data", "MCP_TRANSPORT": "stdio"}),
    "calendar": ("/app/apps/calendar", {"APP_APPS_DATA_ROOT": "/.apps_data", "MCP_TRANSPORT": "stdio"}),
}

MCP_SERVERS = {app_type: (APP_SERVERS[app_type], cwd, env) for app_type, (cwd, env) in _LAUNCH.items()}


def build_mcp_config(task) -> dict:
    declared = [a.type for a in task.environment.apps]
    ordered = _BASE + [t for t in declared if t not in _BASE]
    servers = {}
    for t in ordered:
        if t in NO_SERVER_TYPES:
            continue
        if t not in MCP_SERVERS:
            raise ValueError(f"app type {t!r} has no app to run (apps: {', '.join(sorted(MCP_SERVERS))})")
        name, cwd, env = MCP_SERVERS[t]
        env = dict(env)
        if t in _TENANCY_AWARE:
            env["ACTOR_FS_TENANCY"] = ACTOR_FS_TENANCY_PATH
        if t == "code":
            # Unset on the server means the target agent and coordinator only.
            env["CODE_EXEC_ALLOWED_ACTORS"] = ",".join(code_allowed_actors(task))
        servers[name] = {
            "transport": "stdio",
            "command": "uv",
            "args": ["run", "python", "main.py"],
            "cwd": cwd,
            "env": env,
        }
    return {"mcpServers": servers}
