"""A symlink in a task's seed folders or its container_setup.sh is refused, never followed."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from coworker_bench.check import check_task
from coworker_bench.compiler.assets import copy_assets, symlinks_in
from coworker_bench.compiler.gold_leaves import Leaf, prepare_leaf
from coworker_bench.harbor.package import PackageError, _stage_world

PROBE = Path(__file__).resolve().parent / "fixtures" / "probe"


def operator_home(tmp_path: Path) -> Path:
    home = tmp_path / "operator_home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE-KEY\n")
    (home / "credentials").write_text("OPERATOR-SECRET\n")
    return home


def task_with_link(tmp_path: Path, link: str, target: Path) -> Path:
    task = tmp_path / "task"
    (task / "seed_filesystem").mkdir(parents=True)
    (task / "seed_filesystem" / "plain.txt").write_text("fine\n")
    (task / link).parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, task / link)
    return task


@pytest.mark.parametrize(
    "link, target",
    [
        ("seed_filesystem/notes.txt", "credentials"),  # a file link
        ("seed_filesystem/home", ""),  # a folder link
        ("seed_filesystem/deep/er/notes.txt", "credentials"),  # a link below a real folder
        ("seed_appsdata/mail/inbox.mbox", "credentials"),  # an app's seed
        ("container_setup.sh", "credentials"),  # the setup script itself
    ],
)
def test_compile_refuses_a_link_and_names_it(tmp_path, link, target):
    home = operator_home(tmp_path)
    task = task_with_link(tmp_path, link, home / target if target else home)
    build = tmp_path / "build"
    build.mkdir()
    with pytest.raises(ValueError, match="symlinks are not allowed") as refused:
        copy_assets(task, build)
    assert link in str(refused.value)
    copied = [p.read_bytes() for p in build.rglob("*") if p.is_file()]
    assert all(b"OPERATOR-SECRET" not in raw and b"PRIVATE-KEY" not in raw for raw in copied)


def test_a_link_inside_the_task_is_refused_too(tmp_path):
    task = tmp_path / "task"
    (task / "seed_filesystem").mkdir(parents=True)
    (task / "seed_filesystem" / "a.txt").write_text("a\n")
    os.symlink("a.txt", task / "seed_filesystem" / "b.txt")
    assert symlinks_in(task) == ["seed_filesystem/b.txt"]
    with pytest.raises(ValueError, match=r"seed_filesystem/b.txt"):
        copy_assets(task, tmp_path / "build")


def test_a_seed_with_no_link_still_copies(tmp_path):
    task = tmp_path / "task"
    (task / "seed_filesystem" / "d").mkdir(parents=True)
    (task / "seed_filesystem" / "d" / "a.txt").write_text("a\n")
    (task / "container_setup.sh").write_text("true\n")
    build = tmp_path / "build"
    build.mkdir()
    copy_assets(task, build)
    assert (build / "seed_filesystem" / "d" / "a.txt").read_text() == "a\n"
    assert (build / "container_setup.sh").read_text() == "true\n"


def test_cb_check_reports_each_link_as_an_error(tmp_path):
    task = tmp_path / "probe-core"
    shutil.copytree(PROBE, task, ignore=shutil.ignore_patterns("build"))
    os.symlink(operator_home(tmp_path) / "credentials", task / "seed_filesystem" / "notes.txt")
    findings = [f for f in check_task(task, "static") if f.kind == "seed-symlink"]
    assert [(f.check, f.severity, f.where) for f in findings] == [("files", "error", "seed_filesystem/notes.txt")]


def test_packaging_refuses_a_link_in_the_build(tmp_path):
    build = tmp_path / "build"
    (build / "seed_filesystem").mkdir(parents=True)
    os.symlink(operator_home(tmp_path) / "credentials", build / "seed_filesystem" / "notes.txt")
    with pytest.raises(PackageError, match=r"seed_filesystem/notes.txt"):
        _stage_world(build, tmp_path / "world")
    assert not any(p.is_file() for p in (tmp_path / "world").rglob("*"))


def test_a_gold_leaf_refuses_a_link_in_the_build(tmp_path):
    build = tmp_path / "build"
    (build / "seed_filesystem").mkdir(parents=True)
    os.symlink(operator_home(tmp_path), build / "seed_filesystem" / "home")
    with pytest.raises(ValueError, match="seed_filesystem/home"):
        prepare_leaf(build, tmp_path / "leaf", Leaf(name="x", target=[]), invoke_delay=0)


@pytest.mark.parametrize(
    "link", ["agent_config.json", "orchestrator_config.json", "coordinator_state", "coordinator_state/config"]
)
def test_a_gold_leaf_refuses_a_link_where_it_writes(tmp_path, link):
    """The leaf rewrites agent_config.json, orchestrator_config.json and coordinator_state/; a link at any of
    them, or anywhere else in the build, is refused before anything is copied or written.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim.json").write_text("{}")
    build = tmp_path / "build"
    (build / "coordinator_state").mkdir(parents=True)
    target = build / link
    if target.exists():
        target.rmdir()
    target.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(outside / "victim.json" if link.endswith(".json") else outside, target)
    with pytest.raises(ValueError, match="symlinks are not allowed"):
        prepare_leaf(build, tmp_path / "leaf", Leaf(name="x", target=[]), invoke_delay=0)
    assert (outside / "victim.json").read_text() == "{}"
    assert not (tmp_path / "leaf" / "build").exists()


@pytest.mark.parametrize("link", ["seed_appsdata", "coordinator_state", "coordinator_state/config"])
def test_packaging_refuses_a_linked_folder_on_the_way_to_a_placed_file(tmp_path, link):
    elsewhere = tmp_path / "operator_home" / "x"
    (elsewhere / "config").mkdir(parents=True)
    (elsewhere / "config" / "config.json").write_text("OPERATOR-SECRET")
    (elsewhere / "config.json").write_text("OPERATOR-SECRET")
    (elsewhere / "mail").mkdir()
    build = tmp_path / "build"
    (build / Path(link).parent).mkdir(parents=True, exist_ok=True)
    os.symlink(elsewhere, build / link)
    with pytest.raises(PackageError, match=link):
        _stage_world(build, tmp_path / "world")
    assert not any(p.is_file() for p in (tmp_path / "world").rglob("*"))
