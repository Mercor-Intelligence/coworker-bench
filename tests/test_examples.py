"""Every task the repo ships passes `cb check`, and the example is the freeze fixture's one source."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from coworker_bench.check import check_task
from coworker_bench.compiler import compile_task
from coworker_bench.harbor.package import render_package

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "first-task"
FIXTURE = REPO / "tests" / "tool_surface" / "fixtures" / "larkspur-proof-run"


def shipped_tasks() -> list[Path]:
    """Every task source git tracks: what a newcomer finds and copies. A Harbor package carries the
    task file too, beside its task.toml, and is the compiled output, not a source."""
    out = subprocess.run(
        ["git", "ls-files", "--", "*task.manifest.json"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout
    folders = ((REPO / line).parent for line in out.splitlines())
    return sorted(folder for folder in folders if not (folder / "task.toml").is_file())


def test_the_repo_ships_the_example_and_the_probe():
    assert {EXAMPLE, REPO / "tests" / "fixtures" / "probe"} <= set(shipped_tasks())


@pytest.mark.parametrize("task_dir", shipped_tasks(), ids=lambda p: str(p.relative_to(REPO)))
def test_every_shipped_task_passes_check(task_dir):
    """Every shipped task must pass `check`: the probe must not fail with seat-missing, and the larkspur task
    must not fail with handbook-authority-drift.
    """
    errors = [str(f) for f in check_task(task_dir, "manifest") if f.severity == "error"]
    assert not errors, "\n".join(errors)


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_the_freeze_fixture_is_the_example_compiled(tmp_path, monkeypatch):
    """The fixture is compiler output, so a change to the example must be rebuilt into it
    (tests/tool_surface/rebuild_fixture.sh). Same environment as that script.
    """
    monkeypatch.setenv("GIT_DIR", "/dev/null")
    monkeypatch.setenv("CB_IMAGE", "")
    monkeypatch.setenv("IMAGE_TAG", "")
    build = compile_task(EXAMPLE, tmp_path / "build")
    built, committed = files(build), files(FIXTURE)
    assert sorted(built) == sorted(committed), "run tests/tool_surface/rebuild_fixture.sh"
    stale = [name for name in built if built[name] != committed[name]]
    assert not stale, f"run tests/tool_surface/rebuild_fixture.sh; differs: {stale}"


def test_the_example_packages_with_its_gold_answer(tmp_path):
    task_dir = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, task_dir, ignore=shutil.ignore_patterns("build"))
    compile_task(task_dir)
    package = render_package(task_dir, tmp_path / "packages")
    assert package.gold_leaf == "gold"
    assert (package.out_dir / "solution" / "script.json").is_file()
