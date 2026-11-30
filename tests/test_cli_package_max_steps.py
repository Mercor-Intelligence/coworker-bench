"""`cb package` takes no --max-steps: the step limit is a run-time `--ak` on the reference agent."""

import shutil
from pathlib import Path

import pytest

from coworker_bench.cli.main import main
from coworker_bench.compiler import compile_task

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/first-task"


def test_package_refuses_the_removed_max_steps_flag(tmp_path):
    task = tmp_path / "first-task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    compile_task(task, validate_gold=False)
    with pytest.raises(SystemExit):
        main(["package", str(task), "--out", str(tmp_path / "pk"), "--max-steps", "500"])
