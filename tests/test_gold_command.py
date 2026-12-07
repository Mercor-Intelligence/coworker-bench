"""`cb gold` replays every leaf and compares it with what the leaf declares."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest

from coworker_bench.check import gold
from coworker_bench.cli import main as cli
from coworker_bench.task.loader import load_manifest

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "first-task"
STAGED = (gold.Path("/app") / "runtimes" / "environment").is_dir()
needs_world = pytest.mark.skipif(not STAGED, reason="replaying a leaf boots the world image's /app")


def expected(overall="PASS", failed=(), kind="gold"):
    return gold.Expected("leaf", kind, overall, frozenset(failed))


def observed(health="OK", overall=None, failed=None, ungradeable=()):
    return gold.Observed(
        health=health,
        overall=overall,
        failed_checks=None if failed is None else frozenset(failed),
        ungradeable=list(ungradeable),
    )


def test_a_leaf_that_gets_what_it_declares_has_no_mismatch():
    assert gold.compare(expected(), observed(overall="PASS", failed=[])) == []
    assert gold.compare(expected("FAIL", ["a", "b"], "fork"), observed(overall="FAIL", failed=["b", "a"])) == []
    assert gold.compare(expected("VOID", kind="fork"), observed("VOID", "VOID", [])) == []


def test_a_gold_that_does_not_pass_is_a_mismatch():
    problems = gold.compare(expected(), observed(overall="FAIL", failed=["a"]))
    assert any("expected PASS, got FAIL" in p for p in problems)
    assert any("failed but not in failedChecks: ['a']" in p for p in problems)


def test_a_fork_with_a_different_set_of_failed_checks_is_a_mismatch():
    fork = expected("FAIL", ["a", "b"], "fork")
    assert gold.compare(fork, observed(overall="FAIL", failed=["a"])) == ["expected to fail but passed: ['b']"]
    assert gold.compare(fork, observed(overall="FAIL", failed=["a", "b", "c"])) == [
        "failed but not in failedChecks: ['c']"
    ]


def test_a_fork_with_a_different_verdict_is_a_mismatch():
    assert (
        gold.compare(expected("FAIL", ["a"], "fork"), observed(overall="PASS", failed=[]))[0]
        == "expected FAIL, got PASS"
    )


def test_a_check_the_judge_could_not_decide_is_a_mismatch():
    assert gold.compare(expected(), observed(overall="INCOMPLETE", failed=[], ungradeable=["a"]))


def test_without_the_judge_only_run_health_is_compared():
    assert gold.compare(expected("FAIL", ["a"], "fork"), observed("OK")) == []
    assert gold.compare(expected("VOID", kind="fork"), observed("OK"))
    assert gold.compare(expected(), observed("VOID"))
    assert gold.compare(expected(), observed("unknown"))


def test_every_leaf_of_the_example_is_listed_with_its_expectation():
    task = load_manifest(EXAMPLE / "task.manifest.json")
    assert gold.expectations(task) == [gold.Expected("gold", "gold", "PASS", frozenset())]
    with pytest.raises(gold.CannotReplay, match="no such leaf"):
        gold.expectations(task, ["missing"])


def test_a_leaf_that_cannot_replay_exits_2_and_says_so(tmp_path, capsys):
    def refuse(build, out_dir):
        raise gold.CannotReplay("no world here")

    reports = gold.run_gold(EXAMPLE, judge=False, work_root=tmp_path, replay=refuse)
    assert gold.exit_code(reports) == 2
    assert "no world here" in gold.format_reports(reports, judge=False)


def test_the_report_marks_the_judge_checks_as_not_run_without_the_judge():
    report = gold.LeafReport(expected(), observed("OK"))
    text = gold.format_reports([report], judge=False)
    assert "not run" in text and "partial check" in text
    assert "not run" not in gold.format_reports([report], judge=True)


def test_the_command_is_routed_and_documented():
    args = cli.parser().parse_args(["gold", "some/task", "--no-judge", "--leaf", "a"])
    assert args.func is cli.cmd_gold and args.no_judge and args.leaf == ["a"]
    assert "gold" in cli.parser().format_help()


def task_with_fork(tmp_path: Path, overall: str, failed: list[str]) -> Path:
    """A copy of the example with one fork that plays the gold's script."""
    task = tmp_path / "task"
    shutil.copytree(EXAMPLE, task)
    path = task / "task.manifest.json"
    manifest = json.loads(path.read_text())
    leaves = manifest["goldExecution"]["leaves"]
    leaves.append({**leaves[0], "id": "fork", "kind": "fork", "expected": {"overall": overall, "failedChecks": failed}})
    path.write_text(json.dumps(manifest))
    return task


def a_check_id() -> str:
    return load_manifest(EXAMPLE / "task.manifest.json").checks[0].id


@needs_world
def test_the_example_replays_without_a_key_and_reports_the_judge_checks_as_not_run(tmp_path, capsys):
    task = task_with_fork(tmp_path, "FAIL", [a_check_id()])
    # The repo's own example: trusted, so it replays wherever the world is staged, in a container or not.
    assert cli.main(["gold", str(task), "--no-judge", "--work-root", str(tmp_path / "work"), gold.TRUST_FLAG]) == 0
    out = capsys.readouterr().out
    assert "gold (gold, expects PASS)" in out and "fork (fork, expects FAIL" in out
    assert "not run" in out and "2 of 2 leaves match" in out
    for leaf in ("gold", "fork"):
        assert (tmp_path / "work" / leaf / "world_logs" / gold.SNAPSHOT_NAME).is_file()


@needs_world
def test_a_fork_whose_expectation_does_not_match_exits_non_zero(tmp_path, capsys):
    task = task_with_fork(tmp_path, "VOID", [])
    assert cli.main(["gold", str(task), "--no-judge", "--leaf", "fork", gold.TRUST_FLAG]) == 1
    out = capsys.readouterr().out
    assert "MISMATCH" in out and "expected VOID, but run health is OK" in out


class FakeWorld:
    """Stands in for the world process: like the real one, it fills the world roots and writes a snapshot."""

    roots: ClassVar[list[Path]] = []

    def __init__(self, argv, env, **kwargs):
        for root in self.roots:
            (root / "written-by-the-world.txt").write_text("x")
        logs = Path(env["CB_WORLD_LOGS"])
        logs.mkdir(parents=True, exist_ok=True)
        (logs / gold.SNAPSHOT_NAME).write_bytes(b"")
        self.pid, self.returncode = 0, 0

    def poll(self):
        return 0


def fake_unrooted_host(monkeypatch, tmp_path):
    roots = [tmp_path / "filesystem", tmp_path / ".apps_data"]
    for root in roots:
        root.mkdir()
    app = tmp_path / "app"
    (app / "runtimes" / "environment").mkdir(parents=True)
    FakeWorld.roots = roots
    monkeypatch.setattr(gold, "WORLD_ROOTS", tuple(str(r) for r in roots))
    monkeypatch.setattr(gold.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(gold, "in_container", lambda: True)  # a container without root
    monkeypatch.setenv(gold.APP_ROOT_ENV, str(app))
    monkeypatch.setattr(gold.subprocess, "Popen", FakeWorld)
    monkeypatch.setattr(gold, "_run_agent", lambda *a, **k: None)
    monkeypatch.setattr(gold, "_wait_healthy", lambda *a: None)
    return roots


def test_a_second_leaf_replays_when_the_first_filled_the_roots_without_root(tmp_path, monkeypatch):
    roots = fake_unrooted_host(monkeypatch, tmp_path)
    for leaf in ("one", "two"):
        snapshot = gold.replay_build(tmp_path / "build", tmp_path / leaf)
        assert snapshot.is_file()
        assert all(not any(root.iterdir()) for root in roots)


def test_roots_that_held_files_gold_did_not_create_are_refused_and_kept(tmp_path, monkeypatch):
    roots = fake_unrooted_host(monkeypatch, tmp_path)
    (roots[0] / "mine.txt").write_text("keep")
    with pytest.raises(gold.CannotReplay, match="is not empty"):
        gold.replay_build(tmp_path / "build", tmp_path / "out")
    assert (roots[0] / "mine.txt").read_text() == "keep"


WORLD_ARGV = ["uv", "run", "uvicorn", "coworker_bench.environment.server:app"]


def on_a_host(monkeypatch, tmp_path, *, root: bool):
    monkeypatch.setattr(gold, "in_container", lambda: False)
    monkeypatch.setattr(gold, "_can_isolate_roots", lambda: root)
    monkeypatch.setattr(gold, "WORLD_ROOTS", (str(tmp_path / "fs"), str(tmp_path / "apps")))


@pytest.mark.parametrize("root", [False, True])
def test_outside_a_container_the_replay_is_refused_without_the_trust_flag(monkeypatch, tmp_path, root):
    on_a_host(monkeypatch, tmp_path, root=root)
    with pytest.raises(gold.CannotReplay, match=gold.TRUST_FLAG):
        gold._in_fresh_roots(WORLD_ARGV)


def test_the_trust_flag_lets_the_replay_run_outside_a_container(monkeypatch, tmp_path):
    on_a_host(monkeypatch, tmp_path, root=False)
    assert gold._in_fresh_roots(WORLD_ARGV, trusted=True) == WORLD_ARGV


def test_in_a_container_the_replay_runs_without_the_flag(monkeypatch, tmp_path):
    on_a_host(monkeypatch, tmp_path, root=False)
    monkeypatch.setattr(gold, "in_container", lambda: True)
    assert gold._in_fresh_roots(WORLD_ARGV) == WORLD_ARGV


def test_without_the_right_to_unshare_the_containers_own_roots_are_used(monkeypatch):
    monkeypatch.setattr(gold.os, "geteuid", lambda: 0)
    monkeypatch.setattr(gold.shutil, "which", lambda name: "/usr/bin/unshare")
    monkeypatch.setattr(gold.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    assert not gold._can_isolate_roots()


def test_a_refused_replay_exits_2_and_says_how_to_run_it(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(gold, "in_container", lambda: False)
    monkeypatch.setenv(gold.APP_ROOT_ENV, str(tmp_path))
    (tmp_path / "runtimes" / "environment").mkdir(parents=True)
    assert cli.main(["gold", str(EXAMPLE), "--no-judge"]) == 2
    assert gold.TRUST_FLAG in capsys.readouterr().out


def test_the_trust_flag_is_passed_through(monkeypatch):
    seen = {}
    monkeypatch.setattr(gold, "run_gold", lambda *a, **k: seen.update(k) or [])
    cli.main(["gold", str(EXAMPLE), "--no-judge", gold.TRUST_FLAG])
    assert seen["trusted"] is True
    cli.main(["gold", str(EXAMPLE), "--no-judge"])
    assert seen["trusted"] is False


def test_the_documented_gold_command_is_not_privileged_and_says_what_it_runs():
    readme = (REPO / "src" / "coworker_bench" / "check" / "README.md").read_text()
    block = re.search(r"## Run `cb gold`.*?```bash\n(.*?)```", readme, re.S)
    assert block, "the README's cb gold block moved"
    assert "--privileged" not in block.group(1) and "--cap-add" not in block.group(1)
    assert "container_setup.sh" in readme and "trust" in readme
    root = (REPO / "README.md").read_text()
    row = next(line for line in root.splitlines() if line.startswith("| `cb gold"))
    assert "--privileged" not in row and "trust" in row
