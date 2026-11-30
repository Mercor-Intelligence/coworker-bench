"""actors + environment.apps filesystem spaces → build/coordinator_state/fs_tenancy.json.

The per-actor mount table the fs-rooted MCP servers read via ``ACTOR_FS_TENANCY``, derived from the manifest's
filesystem spaces and their `members`. Each actor gets:
  - one mount per shared space it is a member of, at the space's `root` (usually ``/filesystem``). The
    coordinator is a member of everything.
  - ``/home`` → its private root (``agent_filesystems/<id>``), for every actor except target_agent, which has
    no private folder.
  - ``/`` catch-all → its primary root: the coordinator the shared drive, a coworker its home, target_agent the
    first shared space it is in. An agent in no shared space gets no mounts. `check` refuses a drive the agent
    is left out of (check/file_rules.py, agent-drive).
"""

from __future__ import annotations

from coworker_bench.task.identity import COORDINATOR_ID, TA_ID

# Mirrors mcp_actor.paths and the coordinator state store.
_COORD_ROOT = "/.apps_data/.coordinator"
_AGENT_FS = f"{_COORD_ROOT}/agent_filesystems"
_SUBSTRATE_SHARED_ROOT = "/filesystem"
_HOME = "/home"
_CATCHALL = "/"


def _home_physical(actor_id: str) -> str:
    return f"{_AGENT_FS}/{actor_id}"


def _space_prefix(space) -> str:
    root = (space.root or _SUBSTRATE_SHARED_ROOT).strip()
    return "/" + root.strip("/") if root not in ("", "/") else "/"


def _space_physical(space) -> str:
    """Where the space's content lives: the `/filesystem` space is the substrate seed tree; other shared spaces
    get sibling dirs."""
    if _space_prefix(space) == _SUBSTRATE_SHARED_ROOT:
        return _SUBSTRATE_SHARED_ROOT
    return f"/filesystem_spaces/{space.id}"


def _filesystem_spaces(task) -> list:
    out = []
    for app in task.environment.apps:
        if app.type == "filesystem":
            out.extend(app.spaces or [])
    return out


def _is_member(actor_id: str, space) -> bool:
    return actor_id == COORDINATOR_ID or actor_id in (space.members or [])


def _primary_physical(actor_id: str, member_mounts: list[dict]) -> str | None:
    """The `/` catch-all target, or None. Coordinator: the shared drive. Coworker: its home. Agent (no home):
    the drive if it is a member, else its first shared space."""
    if actor_id == COORDINATOR_ID:
        return _SUBSTRATE_SHARED_ROOT
    if actor_id != TA_ID:
        return _home_physical(actor_id)
    physicals = [m["physical"] for m in member_mounts]
    if _SUBSTRATE_SHARED_ROOT in physicals:
        return _SUBSTRATE_SHARED_ROOT
    return physicals[0] if physicals else None


def build_fs_tenancy(task) -> dict:
    """{actor_id: [{prefix, physical, mode}]} for target_agent + coordinator + every cast member."""
    spaces = [s for s in _filesystem_spaces(task) if s.kind == "shared"]
    actor_ids = [TA_ID, COORDINATOR_ID] + [a.id for a in task.played]
    table: dict[str, list[dict]] = {}
    for aid in actor_ids:
        mounts: list[dict] = []
        seen_prefixes: set[str] = set()
        for s in spaces:
            if not _is_member(aid, s):
                continue
            prefix = _space_prefix(s)
            if prefix in seen_prefixes:
                continue
            seen_prefixes.add(prefix)
            mounts.append({"prefix": prefix, "physical": _space_physical(s), "mode": "rw"})
        primary = _primary_physical(aid, mounts)
        if aid != TA_ID:
            mounts.append({"prefix": _HOME, "physical": _home_physical(aid), "mode": "rw"})
        if primary is not None:
            mounts.append({"prefix": _CATCHALL, "physical": primary, "mode": "rw"})
        table[aid] = mounts
    return table
