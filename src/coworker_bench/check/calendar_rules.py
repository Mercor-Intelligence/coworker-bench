"""The calendar rules: a scripted call or a seed the calendar app cannot honor.

Each rule catches something that otherwise shows up only in a run. The rules:

  app-missing         A scripted line's `action` calls a calendar tool, and the task declares no
                      calendar app. The tool does not exist in the run.
  event-not-seeded    A scripted calendar call reads, updates or deletes an `event_id` that no
                      seeded calendar defines. A new event's id is made by the app, so a script
                      can only name a seeded one.
  duplicate-uid       Two seeded calendars hold an event with the same UID. A read, update or
                      delete by that id acts on the first calendar only.
  space-not-seeded    (warning) The compiler cannot match a calendar space to a seeded .ics file.
"""

from __future__ import annotations

from pathlib import Path

from coworker_bench.check import Finding
from coworker_bench.compiler.calendar_members import calendar_space_files
from coworker_bench.task.cast import scripted_lines
from coworker_bench.task.loader import load_manifest
from coworker_bench.task.model import Task
from coworker_bench.task.tool_catalog import app_of_tool

_EVENT_ACTIONS = ("read", "update", "delete")


def seeded_uids(task_dir: Path) -> dict[str, list[str]]:
    """Each event UID in the seeded calendars → the calendar files (relative paths) that define it."""
    out: dict[str, list[str]] = {}
    root = task_dir / "seed_appsdata" / "calendar"
    for path in sorted(root.rglob("*.ics")) if root.is_dir() else []:
        rel = path.relative_to(task_dir).as_posix()
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.upper().startswith("UID:"):
                files = out.setdefault(line.split(":", 1)[1].strip(), [])
                if rel not in files:
                    files.append(rel)  # a recurring event's overrides repeat a UID within one file
    return out


def _request(action) -> dict:
    request = action.args.get("request")
    return request if isinstance(request, dict) else {}


def lint_task(task: Task, task_dir: Path) -> list[Finding]:
    """Every calendar finding for `task`, whose seeds are under `task_dir`."""
    declared = {app.type for app in task.environment.apps}
    uids = seeded_uids(task_dir)
    findings: list[Finding] = []
    for uid, files in sorted(uids.items()):
        if len(files) > 1:
            findings.append(
                Finding(
                    "calendar",
                    "error",
                    "duplicate-uid",
                    uid,
                    f"the seeded calendars {', '.join(files)} each hold an event with UID {uid!r}. A read, "
                    f"update or delete by that id acts on the first file only. Give each event its own UID",
                )
            )
    for line in scripted_lines(task):
        action = line.action
        app = app_of_tool(action.tool) if action is not None else None
        if app != "calendar":
            continue
        if app not in declared:
            findings.append(
                Finding(
                    app,
                    "error",
                    "app-missing",
                    line.id,
                    f"its action calls {action.tool}, but the task declares no {app} app, so the tool "
                    f"does not exist in the run. Add a {app!r} app to environment.apps",
                )
            )
            continue
        request = _request(action)
        if request.get("action") in _EVENT_ACTIONS:
            event_id = request.get("event_id")
            if isinstance(event_id, str) and event_id not in uids:
                findings.append(
                    Finding(
                        "calendar",
                        "error",
                        "event-not-seeded",
                        line.id,
                        f"its action {request['action']}s calendar event {event_id!r}, which no seeded "
                        f"calendar defines (seeded UIDs: {', '.join(sorted(uids)) or 'none'}). The app "
                        f"refuses it in every run",
                    )
                )
    findings += _spaces_without_a_file(task, task_dir)
    return findings


def _spaces_without_a_file(task: Task, task_dir: Path) -> list[Finding]:
    """Warn when an authored calendar space cannot be matched to a seed file."""
    root = task_dir / "seed_appsdata" / "calendar"
    files = sorted(root.rglob("*.ics"))
    names = ", ".join(path.relative_to(root).as_posix() for path in files) or "none"
    spaces = {space.id for app in task.environment.apps if app.type == "calendar" for space in app.spaces or []}
    mapping = calendar_space_files(spaces, root)
    return [
        Finding(
            "calendar",
            "warning",
            "space-not-seeded",
            space,
            f"calendar space {space!r} has no matching seeded calendar (seeded calendar files: {names}). "
            f"Name the space after the file it means, or seed {space}.ics",
        )
        for space in sorted(spaces - mapping.keys())
    ]


def lint_file(manifest: Path) -> list[Finding]:
    """The calendar findings for the task file at `manifest`."""
    return lint_task(load_manifest(manifest), manifest.parent)
