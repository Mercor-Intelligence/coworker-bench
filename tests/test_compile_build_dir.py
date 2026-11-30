"""`compile --build-dir` deletes the build dir before writing a new build, so it must only delete a build."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from coworker_bench.compiler import BUILD_MARKER, compile_task, is_compiled

PROBE = Path(__file__).resolve().parent / "fixtures" / "probe"


@pytest.fixture
def task(tmp_path: Path) -> Path:
    task_dir = tmp_path / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build"))
    return task_dir


def test_build_dir_equal_to_task_dir_is_refused(task):
    """A build folder equal to the task folder must be refused, so compile does not delete the manifest and
    seeds and then report success.
    """
    with pytest.raises(ValueError, match="contains the task dir"):
        compile_task(task, build_dir=task, validate_gold=False)
    assert (task / "task.manifest.json").is_file()


def test_build_dir_containing_task_dir_is_refused(task):
    """A build folder that contains the task folder must be refused, so compile does not delete the parent
    folder and the task with it.
    """
    with pytest.raises(ValueError, match="contains the task dir"):
        compile_task(task, build_dir=task.parent, validate_gold=False)
    assert (task / "task.manifest.json").is_file()


def test_non_empty_folder_that_is_not_a_build_is_refused(task, tmp_path):
    """A non-empty folder that is not a build must be refused, so a typo'd path does not delete someone's
    notes.
    """
    other = tmp_path / "notes"
    other.mkdir()
    (other / "keep.txt").write_text("mine")
    with pytest.raises(ValueError, match="not a previous build"):
        compile_task(task, build_dir=other, validate_gold=False)
    assert (other / "keep.txt").read_text() == "mine"


def test_previous_build_and_empty_folder_are_replaced(task, tmp_path):
    out = tmp_path / "out"
    compile_task(task, build_dir=out, validate_gold=False)
    assert (out / BUILD_MARKER).is_file() and is_compiled(out)
    (out / "stale.txt").write_text("from an older compile")
    compile_task(task, build_dir=out, validate_gold=False)
    assert not (out / "stale.txt").exists() and is_compiled(out)

    half = tmp_path / "half"
    half.mkdir()
    (half / BUILD_MARKER).write_text("")
    (half / "partial.json").write_text("{}")
    compile_task(task, build_dir=half, validate_gold=False)
    assert is_compiled(half)

    empty = tmp_path / "empty"
    empty.mkdir()
    compile_task(task, build_dir=empty, validate_gold=False)
    assert is_compiled(empty)


def test_default_build_dir_inside_the_task_still_compiles(task):
    compile_task(task, validate_gold=False)
    compile_task(task, validate_gold=False)
    assert is_compiled(task / "build") and (task / "task.manifest.json").is_file()


@pytest.mark.parametrize(
    "space_id,filename",
    [
        ("calendar", "calendar.ics"),
        ("team_calendar", "calendar.ics"),
        ("team_calendar", "weekly.ics"),
    ],
)
def test_calendar_members_are_compiled_for_the_calendar_app(tmp_path, space_id, filename):
    import json

    first_task = Path(__file__).resolve().parents[1] / "examples" / "first-task"
    task = tmp_path / "task"
    shutil.copytree(first_task, task, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((task / "task.manifest.json").read_text())
    for app in manifest["environment"]["apps"]:
        if app["type"] == "calendar":
            app["spaces"] = [{"id": space_id, "kind": "calendar", "members": ["target_agent", "priya_vca"]}]
    calendar = task / "seed_appsdata" / "calendar"
    (calendar / "calendar.ics").rename(calendar / filename)
    (task / "task.manifest.json").write_text(json.dumps(manifest))
    out = compile_task(task, build_dir=tmp_path / "out", validate_gold=False)
    assert json.loads((out / "seed_appsdata" / "calendar" / "members.json").read_text()) == {
        Path(filename).stem: ["target_agent", "priya_vca"]
    }


def test_folder_with_a_build_file_but_no_marker_is_not_a_build(task, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "initial_messages.json").write_text("[]")
    with pytest.raises(ValueError, match="not a previous build"):
        compile_task(task, build_dir=other, validate_gold=False)
    assert (other / "initial_messages.json").is_file()
