"""Small grading holes: how judge answers become one judgement, and what a failed grade leaves behind."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from coworker_bench.grader import claude_code, health, score
from coworker_bench.grader import judge as adj
from coworker_bench.grader.grade import load_checks
from coworker_bench.grader.judge import Judgement
from coworker_bench.grader.run import Run

REPO = Path(__file__).resolve().parents[1]
PROBE = REPO / "tests" / "fixtures" / "probe"
A, B = "checked-in-with-mira", "second"


def claims():
    return load_checks(json.loads((PROBE / "task.manifest.json").read_text()))


def judge(tmp_path: Path, answer, **kw) -> dict[str, Judgement]:
    """Grade the probe's two checks with `answer(brief, session_tag)` standing in for the judge."""

    def runner(brief: str, report: Path):
        tag = report.name.removeprefix("judgements.").removesuffix(".json")
        rows = answer(brief, tag)
        if rows is None:
            return True, "timed out"
        report.write_text(json.dumps({"judgements": rows}))
        return False, ""

    return adj.ask(claims(), "world summary", Run({}), {}, runner=runner, work_root=tmp_path, **kw)


def test_per_check_mode_ignores_answers_to_claims_not_asked(tmp_path):
    """In per-check mode, answers to claims that were not asked must be ignored. When A's session also answers
    B, B must not get two votes (fail, pass), tie, and be recorded `undecidable` / `vague_rubric`, which
    would make the grade INCOMPLETE.
    """

    def answer(brief, tag):
        # Per-check mode gives each claim its own group, in rubric order: g0 is A, g1 is B.
        mine = tag.startswith("g1")
        return [{"id": A, "verdict": "pass"}, {"id": B, "verdict": "pass" if mine else "fail"}]

    got = judge(tmp_path, answer, batch=False)
    assert got[B].verdict == "pass" and got[B].votes == []
    assert got[A].verdict == "pass"


def test_two_different_answers_to_one_claim_are_no_answer(tmp_path):
    """Two different answers to one claim (`fail` then `pass`) must count as no answer. The last one must not
    win and pass the check with no warning.
    """

    def answer(brief, tag):
        return [{"id": A, "verdict": "fail"}, {"id": A, "verdict": "pass"}, {"id": B, "verdict": "pass"}]

    got = judge(tmp_path, answer)
    assert got[A].error and "conflicting" in got[A].error
    assert got[B].verdict == "pass" and got[B].error is None


def test_a_conflict_is_asked_again(tmp_path):
    def answer(brief, tag):
        if tag.endswith("-r1"):
            return [{"id": A, "verdict": "pass"}]
        return [{"id": A, "verdict": "fail"}, {"id": A, "verdict": "pass"}, {"id": B, "verdict": "pass"}]

    assert judge(tmp_path, answer)[A].verdict == "pass"


def test_a_vote_whose_judge_failed_is_not_a_vote(tmp_path):
    """A vote whose judge failed is not a vote. With two votes, a timed-out first vote and a `pass` second must
    not tie and be recorded from the failed vote as `judge_unavailable`.
    """

    def answer(brief, tag):
        return None if tag.startswith("g0-v0") else [{"id": A, "verdict": "pass"}, {"id": B, "verdict": "fail"}]

    got = judge(tmp_path, answer, votes=2)
    assert (got[A].verdict, got[A].error) == ("pass", None)
    assert (got[B].verdict, got[B].error) == ("fail", None)


def test_every_vote_failing_still_records_the_failure(tmp_path):
    got = judge(tmp_path, lambda brief, tag: None, votes=2)
    assert got[A].unreachable and got[A].error


def test_undecidable_lists_only_the_judges_own_answers():
    """`undecidable` must list only the judge's own answers. A check whose judge failed belongs under
    `ungradeable` alone.
    """
    res = score.score(
        claims(),
        {
            A: Judgement(id=A, verdict="undecidable", undecidable_reason="insufficient_evidence"),
            B: Judgement(id=B, verdict="undecidable", error="judge produced no report: timed out"),
        },
        Run({}),
        {},
        "",
    )
    assert res.undecidable == [A]
    assert sorted(res.ungradeable) == [A, B]


def test_a_cited_seed_file_is_the_seed_copy():
    """A cited path ending in `seed/filesystem/a.md` must match the seed copy, not the run's `filesystem/a.md`."""
    members = {"filesystem/a.md": b"x", "seed/filesystem/a.md": b"y"}
    assert score._file_member("/work/seed/filesystem/a.md", members) == "seed/filesystem/a.md"
    assert score._file_member("/work/snapshot/filesystem/a.md", members) == "filesystem/a.md"


@pytest.mark.parametrize("overall", ["INCOMPLETE", "ERROR", ""])
def test_no_grade_that_is_not_a_score_pays_its_score(overall):
    """The adapter must not pay `final_score` for any grade that is not a score. A grade that did not finish
    leaves no reward at all (see test_grading_faults.py), and so does a verdict no grade makes.
    """
    assert score.reward_json(score.GradeResult(overall=overall, final_score=0.5)) is None


def test_a_void_grade_is_flagged_void_and_keeps_its_score():
    assert score.reward_json(score.GradeResult(overall="VOID", final_score=0.5)) == {
        "reward": 0.0,
        "pass": 0.0,
        "void": 1.0,
        "partial_score": 0.5,
    }


def test_the_coworker_judge_uses_the_configured_timeout(monkeypatch, tmp_path):
    seen = {}

    def run_agent(*args, timeout, **kw):
        seen["timeout"] = timeout
        return type("R", (), {"error": None, "output": {}, "cost_usd": None})()

    monkeypatch.setattr("coworker_bench.grader.claude_code.run_agent", run_agent)
    monkeypatch.setenv("CB_JUDGE_TIMEOUT_SEC", "77")
    health.claude_rules_judge(Run({}), work_root=tmp_path)("listing")
    assert seen["timeout"] == 77


@pytest.mark.parametrize(
    "model, key",
    [
        ("fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash", "reasoning_effort"),
        ("claude-opus-5-5", "effort"),
    ],
)
def test_the_harbor_judge_reasons_at_the_configured_effort(monkeypatch, model, key):
    """The Harbor grader must pass the judge its configured effort, not run it at the provider's default
    effort.
    """
    monkeypatch.setenv("CB_JUDGE_MODEL", model)
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "high")
    assert claude_code.judge_call_args() == {key: "high"}
    assert claude_code.checked_call_args(model, claude_code.judge_call_args())
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "")
    assert claude_code.judge_call_args() == {}


def test_a_grader_that_dies_part_way_leaves_no_grade(tmp_path):
    """A grader that writes grade.json and then crashes must leave no grade. A full PASS grade must not stay
    beside grading_error.json and be copied to the artifacts.
    """
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    root = tmp_path / "root"
    for d in ("logs/world", "logs/verifier", "tests/seed/files", "bin"):
        (root / d).mkdir(parents=True)
    (root / "logs/world/final_snapshot.tar.gz").write_bytes(b"snapshot")
    (root / "tests/checks.json").write_text("{}")
    # A stand-in for the grader: writes its grade, then dies before reward.json.
    uv = root / "bin/grader-python"
    uv.write_text(
        f'#!/usr/bin/env bash\necho \'{{"overall": "PASS"}}\' > {root}/logs/verifier/grade.json\n'
        f"echo '{{}}' > {root}/logs/verifier/reward.json\nexit 1\n"
    )
    uv.chmod(0o755)
    script = (REPO / "src/coworker_bench/harbor/templates/test.sh").read_text()
    script = script.replace("/logs/", f"{root}/logs/").replace("GRADE_DIR=/tests", f"GRADE_DIR={root}/tests")
    script = script.replace("GRADER_PYTHON=/app/.venv/bin/python", f"GRADER_PYTHON={uv}")
    (root / "test.sh").write_text(script.replace("cd / &&", f"cd {root} &&"))
    env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}"}
    subprocess.run(["bash", str(root / "test.sh")], env=env, capture_output=True, check=False)
    verifier = root / "logs/verifier"
    assert (verifier / "grading_error.json").is_file()
    assert not (verifier / "grade.json").exists() and not (verifier / "reward.json").exists()
    assert not (root / "logs/artifacts/grade.json").exists()


def test_an_incomplete_grade_is_kept_where_the_error_points(tmp_path):
    """Exit 4 (INCOMPLETE) writes "no reward (see grade.json)" and must keep grade.json, the file that says
    which check the judge could not finish.
    """
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    root = tmp_path / "root"
    for d in ("logs/world", "logs/verifier", "tests/seed/files", "bin"):
        (root / d).mkdir(parents=True)
    (root / "logs/world/final_snapshot.tar.gz").write_bytes(b"snapshot")
    (root / "tests/checks.json").write_text("{}")
    uv = root / "bin/grader-python"
    uv.write_text(
        f'#!/usr/bin/env bash\necho \'{{"overall": "INCOMPLETE", "why": "judge timed out on c3"}}\''
        f" > {root}/logs/verifier/grade.json\nexit 4\n"
    )
    uv.chmod(0o755)
    script = (REPO / "src/coworker_bench/harbor/templates/test.sh").read_text()
    script = script.replace("/logs/", f"{root}/logs/").replace("GRADE_DIR=/tests", f"GRADE_DIR={root}/tests")
    script = script.replace("GRADER_PYTHON=/app/.venv/bin/python", f"GRADER_PYTHON={uv}")
    (root / "test.sh").write_text(script.replace("cd / &&", f"cd {root} &&"))
    env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}"}
    proc = subprocess.run(["bash", str(root / "test.sh")], env=env, capture_output=True, check=False)
    verifier = root / "logs/verifier"
    assert proc.returncode == 4
    error = (verifier / "error.txt").read_text()
    assert "see grade.incomplete.json" in error, error
    assert "judge timed out on c3" in (verifier / "grade.incomplete.json").read_text()
    assert "judge timed out on c3" in (root / "logs/artifacts/grade.incomplete.json").read_text()
    # still no grade and no reward: Harbor must not score it
    assert not (verifier / "grade.json").exists() and not (verifier / "reward.json").exists()


def test_a_void_grade_is_withdrawn_so_nothing_scores_it_as_the_agents_loss(tmp_path):
    """A VOID grade must leave no reward.json: Harbor would score its 0 against the agent for a failure of the
    world's. The grade stays, the reward moves to a name nothing scores, and grading_error.json names the
    world's reasons.
    """
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    root = tmp_path / "root"
    for d in ("logs/world", "logs/verifier", "tests/seed/files", "bin"):
        (root / d).mkdir(parents=True)
    (root / "logs/world/final_snapshot.tar.gz").write_bytes(b"snapshot")
    (root / "tests/checks.json").write_text("{}")
    uv = root / "bin/grader-python"
    grade = json.dumps(
        {
            "overall": "VOID",
            "final_score": 0.5,
            "runHealth": {"verdict": "VOID", "reasons": ["a coworker turn was lost"]},
        }
    )
    reward = json.dumps({"reward": 0.0, "pass": 0.0, "void": 1.0, "partial_score": 0.5})
    uv.write_text(
        f"#!/usr/bin/env bash\necho '{grade}' > {root}/logs/verifier/grade.json\n"
        f"echo '{reward}' > {root}/logs/verifier/reward.json\nexit 0\n"
    )
    uv.chmod(0o755)
    script = (REPO / "src/coworker_bench/harbor/templates/test.sh").read_text()
    script = script.replace("/logs/", f"{root}/logs/").replace("GRADE_DIR=/tests", f"GRADE_DIR={root}/tests")
    script = script.replace("GRADER_PYTHON=/app/.venv/bin/python", f"GRADER_PYTHON={uv}")
    (root / "test.sh").write_text(script.replace("cd / &&", f"cd {root} &&"))
    env = {**os.environ, "PATH": f"{root / 'bin'}:{os.environ['PATH']}"}
    proc = subprocess.run(["bash", str(root / "test.sh")], env=env, capture_output=True, check=False)
    verifier = root / "logs/verifier"
    assert proc.returncode == 5
    assert not (verifier / "reward.json").exists()
    assert json.loads((verifier / "reward.void.json").read_text())["void"] == 1.0
    assert json.loads((verifier / "grade.json").read_text())["overall"] == "VOID"
    error = json.loads((verifier / "grading_error.json").read_text())
    assert error["void"] is True and "a coworker turn was lost" in error["detail"]
    assert (root / "logs/artifacts/reward.void.json").is_file()
    assert not (root / "logs/artifacts/reward.json").exists()


@pytest.mark.parametrize(
    "effort, model, ok",
    [
        ("high", "fireworks_ai/accounts/fireworks/models/x", True),
        ("max", "fireworks_ai/accounts/fireworks/models/x", False),
        ("max", "claude-opus-5-5", True),
        ("hgih", "claude-opus-5-5", False),
        ("Low", "claude-opus-5-5", False),
    ],
)
def test_a_judge_effort_the_model_does_not_take_is_refused(monkeypatch, effort, model, ok):
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", effort)
    monkeypatch.setenv("CB_JUDGE_MODEL", model)
    if ok:
        assert claude_code.judge_call_args()
    else:
        with pytest.raises(ValueError, match="CB_JUDGE_REASONING_EFFORT"):
            claude_code.judge_call_args()


def test_the_default_judge_gives_no_override_warning(monkeypatch, capsys):
    """A Harbor grade sets CB_JUDGE_MODEL to the default judge. That is the same model as the local default, so
    no "JUDGE MODEL OVERRIDDEN" warning is printed; another model still prints it.
    """
    from coworker_bench.versions import JUDGE_MODEL

    monkeypatch.setenv("CB_JUDGE_MODEL", JUDGE_MODEL)
    assert claude_code.judge_model() == JUDGE_MODEL
    monkeypatch.delenv("CB_JUDGE_MODEL")
    assert claude_code.judge_model() == JUDGE_MODEL
    assert capsys.readouterr().err == ""
    monkeypatch.setenv("CB_JUDGE_MODEL", "claude-opus-5-5")
    assert claude_code.judge_model() == "claude-opus-5-5"
    assert "JUDGE MODEL OVERRIDDEN" in capsys.readouterr().err


def test_the_judge_effort_default_sends_the_providers_own(monkeypatch):
    monkeypatch.setenv("CB_JUDGE_REASONING_EFFORT", "default")
    assert claude_code.judge_call_args() == {}


def test_an_empty_declared_variable_is_not_passed_to_claude_code(monkeypatch):
    """The package declares every provider's variables as `${KEY:-}`; an empty one is unset and must not reach
    the judge as a literal empty string.
    """
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("FIREWORKS_API_KEY", "")
    merged = claude_code.agent_env({"ANTHROPIC_API_KEY": "k"})
    assert "OPENAI_API_KEY" not in merged
    assert "FIREWORKS_API_KEY" not in merged
    assert merged["ANTHROPIC_API_KEY"] == "k"


def test_a_set_variable_outside_the_allowlist_is_masked_not_leaked(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "host-key")
    merged = claude_code.agent_env({})
    assert merged["DEEPSEEK_API_KEY"] == ""
