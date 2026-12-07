"""`check` refuses a scripted calendar call, or a calendar seed, that the calendar app cannot honor."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from coworker_bench.check import check_task

ROOT = Path(__file__).resolve().parents[1]
FIRST_TASK = ROOT / "examples" / "first-task"
PROBE = ROOT / "tests" / "fixtures" / "probe"
AT = "2027-03-09T10:00:00-05:00"


def task_dir(tmp_path: Path, mutate) -> Path:
    out = tmp_path / "task"
    shutil.copytree(FIRST_TASK, out, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((out / "task.manifest.json").read_text())
    mutate(manifest, out)
    (out / "task.manifest.json").write_text(json.dumps(manifest))
    return out


def findings(path: Path) -> list:
    return [f for f in check_task(path, "static") if f.check == "calendar"]


def event(event_id: str, tool: str, request: dict) -> dict:
    return {
        "id": event_id,
        "source": "Facilities",
        "trigger": {"at": AT},
        "action": {"tool": tool, "args": {"request": request}},
    }


def calendar(action: str, event_id: str) -> dict:
    return event(
        "ev-cal",
        "calendar_server_calendar",
        {"action": action, "event_id": event_id, "summary": "Weekly ops review (moved)"},
    )


def update_of_an_unseeded_event(m, task):
    m["environment"]["events"].append(calendar("update", "evt_review_does_not_exist"))


def delete_of_an_unseeded_event(m, task):
    m["environment"]["events"].append(calendar("delete", "lpw-ops-0310"))


def calendar_tool_with_no_calendar_app(m, task):
    m["environment"]["apps"] = [app for app in m["environment"]["apps"] if app["type"] != "calendar"]
    m["environment"]["events"].append(event("ev-open", "calendar_server_calendar", {"action": "list"}))


def same_uid_on_two_calendars(m, task):
    seed = task / "seed_appsdata" / "calendar"
    (seed / "owen.ics").write_text((seed / "calendar.ics").read_text())


@pytest.mark.parametrize(
    "mutate, kind, where",
    [
        (update_of_an_unseeded_event, "event-not-seeded", "ev-cal"),
        (delete_of_an_unseeded_event, "event-not-seeded", "ev-cal"),
        (calendar_tool_with_no_calendar_app, "app-missing", "ev-open"),
        (same_uid_on_two_calendars, "duplicate-uid", "lpw-ops-0309"),
    ],
)
def test_check_refuses_a_setup_that_cannot_work(mutate, kind, where, tmp_path):
    errors = [f for f in findings(task_dir(tmp_path, mutate)) if f.severity == "error"]
    assert (kind, where) in [(f.kind, f.where) for f in errors], errors
    assert {f.kind for f in errors} == {kind}, errors


def name_the_space_team_calendar(m, task):
    """first-task's calendar space is `calendar`, after its seeded `calendar.ics`; rename it."""
    for app in m["environment"]["apps"]:
        if app["type"] == "calendar":
            app["spaces"][0]["id"] = "team_calendar"


def test_a_seeded_event_may_be_updated(tmp_path):
    def mutate(m, task):
        m["environment"]["events"].append(calendar("update", "lpw-ops-0309"))

    assert findings(task_dir(tmp_path, mutate)) == []


def test_a_calendar_space_with_no_calendar_file_is_a_warning(tmp_path):
    def mutate(m, task):
        name_the_space_team_calendar(m, task)
        calendar = next(app for app in m["environment"]["apps"] if app["type"] == "calendar")
        calendar["spaces"].append({"id": "other_calendar", "kind": "calendar", "members": ["target_agent"]})

    found = findings(task_dir(tmp_path, mutate))
    assert [(f.severity, f.kind, f.where) for f in found] == [
        ("warning", "space-not-seeded", "other_calendar"),
        ("warning", "space-not-seeded", "team_calendar"),
    ], found
    assert "calendar.ics" in found[0].message


def test_the_shared_calendar_does_not_have_to_match_the_space_name(tmp_path):
    assert findings(task_dir(tmp_path, name_the_space_team_calendar)) == []


def test_a_calendar_space_named_after_its_file_is_fine(tmp_path):
    assert findings(task_dir(tmp_path, lambda m, t: None)) == []


@pytest.mark.parametrize("folder", [FIRST_TASK, PROBE])
def test_the_shipped_tasks_still_pass(folder):
    assert [f for f in check_task(folder, "static") if f.severity == "error"] == []


@pytest.mark.parametrize("app_type", ["meeting", "documents", "pdfs"])
def test_check_refuses_an_app_type_the_world_does_not_serve(app_type, tmp_path):
    """The world has no meeting, documents or pdfs app, so a task that lists one must fail `check` and name the
    app types it may use.
    """

    def mutate(m, task):
        m["environment"]["apps"].append({"type": app_type})

    errors = [f for f in check_task(task_dir(tmp_path, mutate)) if f.severity == "error"]
    assert errors, "check passed a task listing a removed app"
    assert any(f"app type {app_type!r}" in f.message and "calendar" in f.message for f in errors), errors
