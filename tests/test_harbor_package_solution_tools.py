"""A package's solution/ calls only tools the world serves."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from coworker_bench.harbor.package import PackageError, main, render_package
from coworker_bench.task import tool_catalog

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "first-task"
UNKNOWN = "calendar_server_list_events"


def _copy_example(tmp_path: Path) -> Path:
    task = tmp_path / "first-task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    return task


def _call_unknown_tool(task: Path) -> None:
    path = task / "task.manifest.json"
    text = path.read_text(encoding="utf-8")
    assert '"mail_server_list_mails"' in text
    path.write_text(text.replace('"mail_server_list_mails"', f'"{UNKNOWN}"', 1), encoding="utf-8")


def test_unknown_tool_is_not_in_the_catalog():
    assert UNKNOWN not in tool_catalog.known_tool_names()


def test_package_compile_refuses_a_solution_that_calls_an_unknown_tool(tmp_path, capsys):
    task = _copy_example(tmp_path)
    _call_unknown_tool(task)
    assert main([str(task), "--out", str(tmp_path / "packages"), "--compile"]) == 1
    err = capsys.readouterr().err
    assert "FAIL first-task" in err and UNKNOWN in err
    assert not (tmp_path / "packages" / "first-task").exists()


def test_render_package_refuses_an_unknown_tool_in_an_already_compiled_task(tmp_path):
    task = _copy_example(tmp_path)
    assert main([str(task), "--out", str(tmp_path / "ok"), "--compile"]) == 0
    _call_unknown_tool(task)
    with pytest.raises(PackageError, match=UNKNOWN):
        render_package(task, tmp_path / "packages")


def test_the_example_packages(tmp_path):
    task = _copy_example(tmp_path)
    assert main([str(task), "--out", str(tmp_path / "packages"), "--compile"]) == 0
    assert (tmp_path / "packages" / "first-task" / "solution").is_dir()
