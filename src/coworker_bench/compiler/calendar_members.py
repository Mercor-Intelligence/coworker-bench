"""build/seed_appsdata/calendar/members.json: who may use a calendar limited to its members.

Rules are keyed by the calendar file stem. Read by apps/calendar/utils/access.py.
"""

from __future__ import annotations

import json
from pathlib import Path

from coworker_bench.task.model import Task

MEMBERS_PATH = "seed_appsdata/calendar/members.json"
SHARED_CALENDAR_ID = "calendar"


def calendar_space_files(space_ids: set[str], root: Path) -> dict[str, str]:
    seeded = {path.stem.lower() for path in root.rglob("*.ics")}
    mapping = {space: space.lower() for space in space_ids if space.lower() in seeded}
    unmatched = space_ids - mapping.keys()
    unassigned = seeded.difference(mapping.values())
    if len(unmatched) == 1:
        if SHARED_CALENDAR_ID in unassigned:
            mapping[unmatched.pop()] = SHARED_CALENDAR_ID
        elif len(unassigned) == 1:
            mapping[unmatched.pop()] = unassigned.pop()
    return mapping


def write_calendar_members(task: Task, build_dir: Path) -> None:
    """Written only for a world with a calendar space, so any other world compiles byte-identically."""
    path = Path(build_dir) / MEMBERS_PATH
    spaces = [space for app in task.environment.apps if app.type == "calendar" for space in app.spaces or []]
    mapping = calendar_space_files({space.id for space in spaces}, path.parent)
    members = {mapping.get(space.id, space.id): list(space.members) for space in spaces if space.members}
    if not members:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(members, indent=2) + "\n", encoding="utf-8")
