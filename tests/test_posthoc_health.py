"""Run health judged on a finished run is its own record: it retries a refused pass once, uses the grade
judge's model, and never reads or changes the grade.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest
from test_run_health import PROBE, healthy

from coworker_bench.cli import main as cli
from coworker_bench.grader import posthoc
from coworker_bench.grader.claude_code import AgentUnavailable
from coworker_bench.grader.health import CoworkerGrid, JudgementRefused
from coworker_bench.versions import JUDGE_MODEL


def build(tmp_path: Path) -> Path:
    """<tmp>/task.manifest.json beside <tmp>/build/final_snapshot.tar.gz, with a grade already there."""
    (tmp_path / "task.manifest.json").write_text((PROBE / "task.manifest.json").read_text())
    out = tmp_path / "build"
    out.mkdir()
    with tarfile.open(out / "final_snapshot.tar.gz", "w:gz") as tar:
        for name, data in healthy().items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    (out / "grade.json").write_text('{"overall": "PASS"}')
    return out


def judge_that(monkeypatch, *outcomes):
    """Each judged grid takes the next outcome: an exception is raised, a grid is returned."""
    calls = []

    def rule_grid(task, run, judge):
        calls.append(1)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(posthoc.health, "rule_grid", rule_grid)
    return calls


def test_a_refused_pass_is_judged_once_more(monkeypatch, tmp_path):
    calls = judge_that(monkeypatch, JudgementRefused("broke entries had no detail"), CoworkerGrid())
    build_dir = build(tmp_path)
    assert posthoc.main([str(build_dir)]) == 0
    record = json.loads((build_dir / posthoc.RECORD).read_text())
    assert len(calls) == 2
    assert record["status"] == "completed" and record["runHealth"]["verdict"] == "OK"


def test_two_failures_keep_both_reasons_and_record_failed(monkeypatch, tmp_path, capsys):
    calls = judge_that(monkeypatch, JudgementRefused("first reason"), TimeoutError("second reason"))
    build_dir = build(tmp_path)
    assert posthoc.main([str(build_dir)]) == 4
    record = json.loads((build_dir / posthoc.RECORD).read_text())
    assert len(calls) == 2
    assert record["status"] == "failed" and record["runHealth"]["coworkers"] is None
    reason = record["runHealth"]["coworkers_unknown"]
    assert "first reason" in reason and "second reason" in reason


def test_the_record_names_the_grade_judge_model_and_leaves_the_grade_alone(monkeypatch, tmp_path):
    monkeypatch.delenv("CB_JUDGE_MODEL", raising=False)
    judge_that(monkeypatch, CoworkerGrid())
    build_dir = build(tmp_path)
    before = (build_dir / "grade.json").read_bytes()
    assert posthoc.main([str(build_dir)]) == 0
    assert json.loads((build_dir / posthoc.RECORD).read_text())["model"] == JUDGE_MODEL
    assert (build_dir / "grade.json").read_bytes() == before


def test_a_record_cannot_be_written_over_a_grade(tmp_path):
    with pytest.raises(ValueError):
        posthoc.write_record({}, tmp_path / "grade.json")


def test_the_health_command_reaches_the_judge(monkeypatch, tmp_path):
    judge_that(monkeypatch, CoworkerGrid())
    build_dir = build(tmp_path)
    out = tmp_path / "elsewhere" / "health.json"
    assert cli.main(["health", str(build_dir), "--out", str(out)]) == 0
    assert out.is_file()


def test_an_unavailable_judge_exits_3_and_writes_no_record(monkeypatch, tmp_path, capsys):
    calls = judge_that(monkeypatch, AgentUnavailable("claude CLI not found"))
    build_dir = build(tmp_path)
    assert posthoc.main([str(build_dir)]) == 3
    assert len(calls) == 1
    assert not (build_dir / posthoc.RECORD).exists()
    assert "claude CLI not found" in capsys.readouterr().err


def test_an_invalid_task_never_reaches_the_judge_and_records_failed(monkeypatch, tmp_path, capsys):
    calls = judge_that(monkeypatch, CoworkerGrid())
    build_dir = build(tmp_path)
    (tmp_path / "task.manifest.json").write_text(json.dumps({"not": "a task"}))
    assert posthoc.main([str(build_dir)]) == 4
    record = json.loads((build_dir / posthoc.RECORD).read_text())
    assert calls == []
    assert record["status"] == "failed" and record["runHealth"]["verdict"] == "unknown"
    assert "run health could not run" in " ".join(record["runHealth"]["unknown"])


def test_a_check_that_fails_before_the_judge_records_failed(monkeypatch, tmp_path):
    calls = judge_that(monkeypatch, CoworkerGrid())

    def broken(task, run, coworkers=None):
        raise RuntimeError("record unreadable")

    monkeypatch.setattr(posthoc.health, "assess", broken)
    build_dir = build(tmp_path)
    assert posthoc.main([str(build_dir)]) == 4
    record = json.loads((build_dir / posthoc.RECORD).read_text())
    assert calls == []
    assert record["status"] == "failed"
    assert "record unreadable" in " ".join(record["runHealth"]["unknown"])


def test_a_verdict_with_other_unknowns_is_still_completed(monkeypatch, tmp_path):
    judge_that(monkeypatch, CoworkerGrid())
    build_dir = build(tmp_path)
    (tmp_path / "task.manifest.json").write_text((PROBE / "task.manifest.json").read_text())
    assert posthoc.main([str(build_dir)]) == 0
    assert json.loads((build_dir / posthoc.RECORD).read_text())["status"] == "completed"
