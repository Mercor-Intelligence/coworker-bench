"""`goldExecution.liveGold` names the gold leaf to replay with every coworker live, and the checks that replay
must pass.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from coworker_bench.compiler import compile_task
from coworker_bench.compiler.gold_execution import lower_gold_execution
from coworker_bench.harbor.package import render_package
from coworker_bench.task.model import Task

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "first-task"
CHECK = "told-press-of-approval"


def example(live_gold: dict | None = None) -> dict:
    manifest = json.loads((EXAMPLE / "task.manifest.json").read_text())
    if live_gold is not None:
        manifest["goldExecution"]["liveGold"] = live_gold
    return manifest


@pytest.mark.parametrize(
    "live_gold", [{"leaf": "gold"}, {"leaf": "gold", "gates": []}, {"leaf": "gold", "gates": [CHECK]}]
)
def test_live_gold_names_the_gold_leaf_and_its_gates(live_gold):
    task = Task.model_validate(example(live_gold))
    assert task.goldExecution.liveGold.leaf == "gold"
    assert task.goldExecution.liveGold.gates == live_gold.get("gates", [])


@pytest.mark.parametrize(
    "live_gold, message",
    [
        ({"leaf": "fork-x", "gates": []}, "must be the kind='gold' leaf"),
        ({"leaf": "gold", "gates": ["no-such-check"]}, "unknown gate"),
        ({"leaf": "gold", "gates": [CHECK, CHECK]}, "duplicates"),
        ({"leaf": "gold", "gates": [], "trials": 3}, "trials"),
        ({"gates": [CHECK]}, "leaf"),
    ],
)
def test_a_bad_live_gold_is_refused(live_gold, message):
    with pytest.raises(ValidationError, match=message):
        Task.model_validate(example(live_gold))


def test_the_gold_leaves_do_not_change():
    plain = lower_gold_execution(Task.model_validate(example()).goldExecution)
    live = lower_gold_execution(Task.model_validate(example({"leaf": "gold", "gates": [CHECK]})).goldExecution)
    assert plain == live


def _package(root: Path, manifest: dict) -> dict[str, bytes]:
    task_dir = root / EXAMPLE.name
    shutil.copytree(EXAMPLE, task_dir, ignore=shutil.ignore_patterns("build", "task.manifest.json"))
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest, indent=2))
    build = compile_task(task_dir)
    out = render_package(task_dir, root / "packages").out_dir
    files = {f"build/{p.relative_to(build)}": p.read_bytes() for p in build.rglob("*") if p.is_file()}
    files.update({f"package/{p.relative_to(out)}": p.read_bytes() for p in out.rglob("*") if p.is_file()})
    return files


def test_the_world_and_the_package_do_not_change(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", "/dev/null")
    plain = _package(tmp_path / "plain", example())
    live = _package(tmp_path / "live", example({"leaf": "gold", "gates": [CHECK]}))
    assert plain.keys() == live.keys()
    changed = sorted(k for k in plain if plain[k] != live[k])
    # The checks file carries no gold execution, so the verifier and the world are the same; what
    # differs is the hash of the task file that the build stamps, and the task file itself at the
    # package root, in its goldExecution alone.
    assert changed == ["build/orchestrator_config.json", "package/task.manifest.json"], changed
    a, b = json.loads(plain[changed[0]]), json.loads(live[changed[0]])
    assert a["revision"].pop("manifest_sha") != b["revision"].pop("manifest_sha")
    a, b = json.loads(plain[changed[1]]), json.loads(live[changed[1]])
    assert a.pop("goldExecution") != b.pop("goldExecution")
    assert a == b
    assert a == b
