"""`check` refuses a filesystem setup, or a coworker's scripted file call, the world cannot honor."""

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
    mutate(manifest)
    (out / "task.manifest.json").write_text(json.dumps(manifest))
    return out


def files_errors(path: Path) -> list:
    return [f for f in check_task(path, "static") if f.check == "files" and f.severity == "error"]


def app(m: dict, app_type: str) -> dict:
    return next(a for a in m["environment"]["apps"] if a["type"] == app_type)


def drive(m: dict) -> dict:
    return app(m, "filesystem")["spaces"][0]


def add_space(space: dict):
    return lambda m: app(m, "filesystem")["spaces"].append(space)


def set_root(root: str):
    return lambda m: drive(m).update(root=root)


def scripted_call(actor: str, tool: str, args: dict, *, on_drive: bool):
    """`actor` makes one scripted file call; `on_drive` also makes them a member of the drive."""

    def mutate(m: dict) -> None:
        if on_drive:
            drive(m)["members"].append(actor)
        coworker = next(a for a in m["actors"] if a["id"] == actor)
        coworker["vca"].setdefault("moves", []).append(
            {"id": "mv-read", "trigger": {"at": AT}, "say": {"action": {"tool": tool, "args": args}}}
        )

    return mutate


def read_csv(actor: str, path: str, *, on_drive: bool):
    return scripted_call(actor, "sheets_server_read_csv", {"input": {"file_path": path}}, on_drive=on_drive)


def create_sheet(directory: str, *, on_drive: bool = True):
    return scripted_call(
        "priya_vca",
        "sheets_server_create_spreadsheet",
        {"input": {"directory": directory, "file_name": "stock.xlsx", "sheets": [{"name": "S"}]}},
        on_drive=on_drive,
    )


def list_files(path: str):
    return scripted_call("priya_vca", "filesystem_server_list_files", {"path": path}, on_drive=False)


@pytest.mark.parametrize(
    "mutate, kind, where",
    [
        (lambda m: app(m, "code")["access"].append("priya_vca"), "code-access", "priya_vca"),
        (
            add_space({"id": "team", "kind": "shared", "root": "/team", "members": ["target_agent", "priya_vca"]}),
            "space-root",
            "team",
        ),
        (
            add_space({"id": "homes", "kind": "shared", "root": "/home", "members": ["target_agent", "priya_vca"]}),
            "space-root",
            "homes",
        ),
        (set_root("/"), "space-root", "shared_drive"),
        (
            add_space({"id": "second", "kind": "shared", "root": "/filesystem", "members": ["priya_vca"]}),
            "space-root",
            "second",
        ),
        (
            add_space({"id": "priya_home", "kind": "home", "root": "/priya", "members": ["priya_vca"]}),
            "space-kind-home",
            "priya_home",
        ),
        (read_csv("priya_vca", "/jobs/job-status.csv", on_drive=True), "coworker-path", "mv-read"),
        (read_csv("priya_vca", "/jobs/job-status.csv", on_drive=False), "coworker-path", "mv-read"),
        (read_csv("priya_vca", "/filesystem/jobs/job-status.csv", on_drive=False), "coworker-path", "mv-read"),
        (create_sheet("/jobs"), "coworker-path", "mv-read"),
        (create_sheet("/filesystem/ops", on_drive=False), "coworker-path", "mv-read"),
        (lambda m: drive(m).update(members=["priya_vca"]), "agent-drive", "shared_drive"),
    ],
    ids=[
        "code-access",
        "root-team",
        "root-home",
        "root-slash",
        "two-drives",
        "kind-home",
        "agent-path-member",
        "agent-path-non-member",
        "drive-path-non-member",
        "create-directory-agent-path",
        "create-directory-non-member",
        "agent-off-drive",
    ],
)
def test_check_refuses_a_setup_that_cannot_work(mutate, kind, where, tmp_path):
    errors = files_errors(task_dir(tmp_path, mutate))
    assert [(f.kind, f.where) for f in errors] == [(kind, where)], errors


@pytest.mark.parametrize(
    "mutate",
    [
        read_csv("priya_vca", "/filesystem/jobs/job-status.csv", on_drive=True),
        read_csv("priya_vca", "/home/notes.csv", on_drive=False),
        read_csv("priya_vca", "/notes.csv", on_drive=False),  # her own folder; she may have made it
        lambda m: (drive(m)["members"].append("priya_vca"), app(m, "code")["access"].append("priya_vca")),
        create_sheet("/filesystem/jobs"),
        create_sheet("/", on_drive=False),  # a create in her own root
        list_files("/"),
        list_files("."),
    ],
    ids=[
        "drive-path-member",
        "home-path",
        "own-folder",
        "code-access-member",
        "create-directory-on-drive",
        "create-directory-own-root",
        "own-root-slash",
        "own-root-dot",
    ],
)
def test_a_setup_the_world_can_honor_is_fine(mutate, tmp_path):
    assert files_errors(task_dir(tmp_path, mutate)) == []


@pytest.mark.parametrize("folder", [FIRST_TASK, PROBE])
def test_the_shipped_tasks_still_pass(folder):
    assert [f for f in check_task(folder, "static") if f.severity == "error"] == []


def test_a_task_with_no_shared_drive_warns_that_the_agent_sees_no_files(tmp_path):
    def no_drive(m: dict) -> None:
        m["environment"]["apps"] = [a for a in m["environment"]["apps"] if a["type"] != "filesystem"]

    folder = task_dir(tmp_path, no_drive)
    findings = [f for f in check_task(folder, "static") if f.check == "files"]
    assert [(f.severity, f.kind) for f in findings] == [("warning", "agent-drive")], findings
