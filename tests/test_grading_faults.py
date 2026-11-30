"""A grade our judge could not finish leaves no reward, and an old judge report is never read again."""

from __future__ import annotations

import io
import json
import shutil
import sys
import tarfile
from pathlib import Path

import pytest

from coworker_bench.grader.claude_code import AgentUnavailable
from coworker_bench.grader.grade import grade
from coworker_bench.grader.inputs import GradeInputs
from coworker_bench.task.run_bundle import COORDINATOR_ROOT, RUN_END_PATH

REPO = Path(__file__).resolve().parents[1]
PROBE = REPO / "tests" / "fixtures" / "probe"
sys.path.insert(0, str(REPO / "src" / "coworker_bench" / "harbor" / "container"))
import grade_to_reward  # noqa: E402


def graded_run(tmp_path: Path, coordinator: dict | None = None) -> GradeInputs:
    task_dir = tmp_path / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build"))
    build = task_dir / "build"
    (build / "seed_filesystem").mkdir(parents=True)
    snapshot = build / "final_snapshot.tar.gz"
    with tarfile.open(snapshot, "w:gz") as t:
        for name, data in (
            ("filesystem/memo.md", b"memo\n"),
            (RUN_END_PATH, b'{"reason": "sign_off", "at": "2027-01-05T08:00:00+00:00"}'),
            (COORDINATOR_ROOT + "config/config.json", json.dumps(coordinator or {}).encode()),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return GradeInputs.from_build(build, snapshot)


def passing_judge(brief: str, report: Path):
    report.write_text(
        json.dumps(
            {"judgements": [{"id": "checked-in-with-mira", "verdict": "pass"}, {"id": "second", "verdict": "pass"}]}
        )
    )
    return False, ""


def timed_out_judge(brief: str, report: Path):
    return True, "timed out after 3600s"


def test_a_judge_timeout_after_an_earlier_grade_does_not_reuse_that_grade(tmp_path):
    """A judge timeout after an earlier grade must not reuse that grade. The second grade must not read the
    first grade's report and come out PASS 1.0.
    """
    inputs, work = graded_run(tmp_path), tmp_path / "judge"
    first = grade(inputs, runner=passing_judge, work_root=work)
    assert first.overall == "PASS"
    second = grade(inputs, runner=timed_out_judge, work_root=work)
    assert second.overall == "INCOMPLETE" and second.final_score is None


def test_an_earlier_snapshot_does_not_linger_beside_this_one(tmp_path):
    from coworker_bench.grader.claude_code import write_files as extract_snapshot

    dest = tmp_path / "snapshot"
    extract_snapshot({"filesystem/old.md": b"old"}, dest)
    extract_snapshot({"filesystem/new.md": b"new"}, dest)
    assert sorted(p.name for p in (dest / "filesystem").iterdir()) == ["new.md"]


def test_no_judge_available_is_a_grading_fault_not_a_verdict(tmp_path):
    """A missing CLI or gateway must be a grading fault, not a verdict such as `judge_malformed`, INCOMPLETE
    and reward 0.
    """

    def no_judge(brief: str, report: Path):
        raise AgentUnavailable("claude-agent-sdk is not installed in this environment")

    with pytest.raises(AgentUnavailable):
        grade(graded_run(tmp_path), runner=no_judge, work_root=tmp_path / "judge")


@pytest.mark.parametrize("judge, exit_code, rewarded", [(timed_out_judge, 4, False), (passing_judge, 0, True)])
def test_the_verifier_writes_a_reward_only_for_a_finished_grade(tmp_path, monkeypatch, judge, exit_code, rewarded):
    """The verifier must write a reward only for a finished grade. A judge timeout must not write {"reward":
    0.0, "void": 1.0}, which Harbor would average in as a loss.
    """
    inputs = graded_run(tmp_path)
    out = tmp_path / "verifier"
    monkeypatch.setattr(grade_to_reward, "OUT", out)
    monkeypatch.setattr(grade_to_reward, "load_inputs", lambda *a: inputs)
    monkeypatch.setattr(grade_to_reward, "grade", lambda inp, **kw: grade(inp, **{**kw, "runner": judge}))
    assert grade_to_reward.main(Path("c"), Path("s"), Path("n")) == exit_code
    assert (out / "reward.json").is_file() is rewarded
    assert (out / "grade.json").is_file()


def test_a_bad_judge_effort_stops_the_verifier_before_any_work(tmp_path, monkeypatch):
    """The first step of the verifier reads the effort setting: a typo fails here, with its name in the
    message, before the snapshot is read or the judge is called.
    """
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "hgih")
    monkeypatch.setattr(grade_to_reward, "OUT", tmp_path / "out")

    def not_reached(*args, **kwargs):
        raise AssertionError("the grade must not start")

    monkeypatch.setattr(grade_to_reward, "load_inputs", not_reached)
    monkeypatch.setattr(grade_to_reward, "grade", not_reached)
    with pytest.raises(SystemExit) as exit_info:
        grade_to_reward.main(Path("c"), Path("s"), Path("n"))
    assert "CB_JUDGE_REASONING_EFFORT" in str(exit_info.value) and "hgih" in str(exit_info.value)
    assert not (tmp_path / "out").exists()


def test_an_unknown_judge_provider_stops_the_verifier_before_any_work(tmp_path, monkeypatch):
    monkeypatch.setenv("CB_PACKAGED_JUDGE_MODEL", "fireworks_ai/example")
    monkeypatch.setenv("CB_JUDGE_MODEL", "")
    monkeypatch.setenv("CB_MODEL_PROVIDER", "unknown")
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "default")
    monkeypatch.setattr(grade_to_reward, "OUT", tmp_path / "out")
    with pytest.raises(SystemExit) as exit_info:
        grade_to_reward.main(Path("c"), Path("s"), Path("n"))
    assert str(exit_info.value) == (
        "the judge's settings are invalid: CB_MODEL_PROVIDER='unknown': choose fireworks, openrouter, together, deepseek"
    )
    assert not (tmp_path / "out").exists()


def test_grade_json_records_the_judge_and_the_worlds_coworker_routes(tmp_path, monkeypatch):
    coordinator = {
        "agents": {
            "coworker_a": {
                "vca_harness_config": {
                    "orchestrator_model": "openrouter/deepseek/deepseek-v4.1-flash",
                    "orchestrator_extra_args": {"reasoning_effort": "none", "temperature": 0.5},
                },
            },
            "coworker_b": {"vca_harness_config": {"orchestrator_model": "anthropic/claude-sonnet-4-6"}},
            "scripted": {},
        }
    }
    inputs = graded_run(tmp_path, coordinator)
    out = tmp_path / "verifier"
    monkeypatch.setenv("CB_JUDGE_MODEL", "claude-sonnet-4-6")
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "high")
    monkeypatch.setenv("CB_VCA_MODEL", "unused/host-setting")
    monkeypatch.setattr(grade_to_reward, "OUT", out)
    monkeypatch.setattr(grade_to_reward, "load_inputs", lambda *a: inputs)
    monkeypatch.setattr(grade_to_reward, "grade", lambda inp, **kw: grade(inp, **{**kw, "runner": passing_judge}))
    assert grade_to_reward.main(Path("c"), Path("s"), Path("n")) == 0
    data = json.loads((out / "grade.json").read_text())
    assert data["judgeRoute"] == {"provider": "anthropic", "model": "claude-sonnet-4-6", "reasoning_effort": "high"}
    assert data["coworkerRoutes"] == {
        "coworker_a": {
            "provider": "openrouter",
            "model": "openrouter/deepseek/deepseek-v4.1-flash",
            "reasoning_effort": "none",
        },
        "coworker_b": {"provider": "anthropic", "model": "anthropic/claude-sonnet-4-6", "reasoning_effort": None},
    }
    assert json.loads((out / "reward.json").read_text()) == {"reward": 1.0, "pass": 1}
