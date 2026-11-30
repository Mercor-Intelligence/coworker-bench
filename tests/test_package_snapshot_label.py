"""`cb package --snapshot` stamps every package with the label given, such as a release version."""

import shutil
import tomllib
from pathlib import Path

from coworker_bench.harbor.package import main

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "first-task"


def test_a_release_label_replaces_the_commit_in_task_toml(tmp_path):
    task = tmp_path / "first-task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    assert main([str(task), "--out", str(tmp_path / "packages"), "--compile", "--snapshot", "v1.0.0"]) == 0
    package = tmp_path / "packages" / "first-task"
    toml = tomllib.loads((package / "task.toml").read_text())
    assert toml["metadata"]["coworker_bench_snapshot"] == "v1.0.0"
