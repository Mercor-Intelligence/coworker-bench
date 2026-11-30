"""The file rules: a filesystem setup, or a coworker's scripted file call, the world cannot honor.

The world would ignore such a setup, or send a coworker's call somewhere unintended. The rules:

  space-kind-home     A filesystem space of kind `home`. The world builds no such space: every
                      person already has a private `/home`.
  space-root          A shared space whose `root` is not `/filesystem`, or two spaces with that root.
                      Only `/filesystem` is seeded from `seed_filesystem/` and saved for the judge.
                      Another root is empty and lost at the end, and `/` or `/home` hides the
                      seed or the private home.
  agent-drive         The agent is not a member of the shared drive. Its file tools would see
                      nothing, but code runs in `/filesystem` and the agent may always run code, so
                      it would read and change the drive anyway. A task with no shared drive at all
                      gets a warning: the agent's file tools see nothing.
  code-access         A coworker in the code app's `access` who is not a member of the shared drive.
                      Code runs in `/filesystem`, so that coworker could read and change the drive.
  coworker-path       A coworker's scripted file call names a path the coworker cannot see. A
                      coworker's `/` is its own private folder, not the drive, so the agent's
                      path `/jobs/x.csv` is the coworker's `/filesystem/jobs/x.csv`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path, PurePosixPath

from coworker_bench.check import Finding
from coworker_bench.task.cast import scripted_lines
from coworker_bench.task.loader import load_manifest
from coworker_bench.task.model import Task
from coworker_bench.task.tool_catalog import app_of_tool, call_parameters

DRIVE = "/filesystem"
TARGET = "target_agent"
_FILE_APPS = ("filesystem", "spreadsheets", "code")


def _is_path_argument(name: str) -> bool:
    """`path`, `directory` and any `*_path` name a place on disk; `file_name` and the rest do not."""
    return name in ("path", "directory") or name.endswith("_path")


@lru_cache(maxsize=1)
def _path_keys() -> frozenset[str]:
    """Every argument of a file tool that names a path, read from the tool catalog's argument
    contracts (nested request objects included), so a new path argument is never missed."""
    names: set[str] = set()

    def walk(params) -> None:
        for name, _required, kind in params:
            if _is_path_argument(name):
                names.add(name)
            stack = [kind]
            while stack:
                t = stack.pop()
                if isinstance(t, tuple) and t[0] == "object":
                    walk(t[1][0])
                elif isinstance(t, tuple) and t[0] == "list":
                    stack.append(t[1])
                elif isinstance(t, tuple) and t[0] == "union":
                    stack.extend(t[1])

    for tool, params in call_parameters().items():
        if app_of_tool(tool) in _FILE_APPS:
            walk(params)
    return frozenset(names)


def _root(space) -> str:
    """A space's root as the world mounts it (`compiler/fs_tenancy.py`): no root means the drive."""
    root = (space.root or DRIVE).strip()
    return "/" + root.strip("/") if root.strip("/") else "/"


def _paths(value):
    """Every string under a path key, at any depth of the call's arguments."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in _path_keys() and isinstance(inner, str):
                yield inner
            else:
                yield from _paths(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _paths(inner)


def _under(path: str, root: str) -> bool:
    return root == "/" or path == root or path.startswith(root + "/")


def lint_task(task: Task, task_dir: Path) -> list[Finding]:
    """Every file-rule finding for `task`, whose seeds are under `task_dir`."""
    spaces = [s for app in task.environment.apps if app.type == "filesystem" for s in app.spaces or []]
    shared = [s for s in spaces if s.kind == "shared"]
    findings: list[Finding] = []
    for s in spaces:
        if s.kind == "home":
            findings.append(
                Finding(
                    "files",
                    "error",
                    "space-kind-home",
                    s.id,
                    "a filesystem space of kind 'home' is never built: the world gives every person a "
                    "private /home already. Remove it, or make it a 'shared' space rooted at /filesystem",
                )
            )
    drives = [s for s in shared if _root(s) == DRIVE]
    for s in shared:
        if _root(s) != DRIVE:
            findings.append(
                Finding(
                    "files",
                    "error",
                    "space-root",
                    s.id,
                    f"its root is {s.root!r}. Only {DRIVE} is seeded from seed_filesystem/ and saved for "
                    f"the judge at the end of a run; any other root starts empty and is lost"
                    + (
                        ", and this one hides the seed or every member's private /home"
                        if _root(s) in ("/", "/home")
                        else ""
                    )
                    + f". Root it at {DRIVE}",
                )
            )
    for s in drives[1:]:
        findings.append(
            Finding(
                "files",
                "error",
                "space-root",
                s.id,
                f"{drives[0].id!r} is already rooted at {DRIVE}; two spaces cannot share one root. "
                f"Merge their members into one space",
            )
        )
    drive_members = {m for s in drives for m in s.members}
    if drives and TARGET not in drive_members:
        findings.append(
            Finding(
                "files",
                "error",
                "agent-drive",
                drives[0].id,
                f"{TARGET} is not a member of the shared drive, so its file tools see nothing there. "
                f"Code runs in {DRIVE} and the agent may always run code, so it would still read and "
                f"change the drive. Add {TARGET} to the drive's members",
            )
        )
    elif not shared:
        findings.append(
            Finding(
                "files",
                "warning",
                "agent-drive",
                TARGET,
                f"the task has no shared drive, so the agent's file tools see nothing. Code still runs "
                f"in {DRIVE}. Add a filesystem space of kind 'shared' rooted at {DRIVE} with {TARGET} "
                f"as a member",
            )
        )
    for app in task.environment.apps:
        if app.type != "code":
            continue
        for actor in app.access or []:
            if actor != TARGET and actor not in drive_members:
                findings.append(
                    Finding(
                        "files",
                        "error",
                        "code-access",
                        actor,
                        f"{actor} is in the code app's access but is not a member of the shared drive. "
                        f"Code runs in {DRIVE}, so {actor} could read and change the drive. Remove them "
                        f"from access, or add them to the drive's members",
                    )
                )
    for line in scripted_lines(task):
        actor, action = line.attributed_to, line.action
        if actor is None or action is None or app_of_tool(action.tool) not in _FILE_APPS:
            continue
        mine = [_root(s) for s in shared if actor in s.members]
        theirs = [_root(s) for s in shared if actor not in s.members and _root(s) != "/"]
        for raw in _paths(action.args):
            path = str(PurePosixPath("/" + raw.lstrip("/")))
            # `/` (or `.`) is the coworker's own root, which it may always use.
            if path == "/" or any(_under(path, root) for root in [*mine, "/home"]):
                continue
            if any(_under(path, root) for root in theirs):
                why = f"is inside a shared space {actor} is not a member of"
            elif (task_dir / "seed_filesystem" / path.lstrip("/")).exists():
                why = f"is where the agent sees a seeded file, but {actor}'s / is its own private folder. " + (
                    f"On the drive, {actor} sees it at {DRIVE}{path}"
                    if DRIVE in mine
                    else f"{actor} is not a member of the drive"
                )
            else:
                continue  # a file in the coworker's own folder; it may make it itself
            findings.append(
                Finding(
                    "files",
                    "error",
                    "coworker-path",
                    line.id,
                    f"{actor}'s {action.tool} names {raw!r}, which {why}. The call misses in every run",
                )
            )
    return findings


def lint_file(manifest: Path) -> list[Finding]:
    """The file-rule findings for the task file at `manifest`."""
    return lint_task(load_manifest(manifest), manifest.parent)
