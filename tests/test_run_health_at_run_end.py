"""Run health at the edge of a run: a turn the run end cut off, and a coworker-rules judge that failed."""

from __future__ import annotations

import json
from pathlib import Path

from coworker_bench.environment.coordinator.lifecycle import RUN_ENDED
from coworker_bench.grader.health import (
    CoworkerGrid,
    JudgementRefused,
    RuleEntry,
    assess,
)
from coworker_bench.grader.run import Run
from coworker_bench.grader.score import GradeResult, reward_json, with_run_health
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import EVENTS_ROOT, RUN_END_PATH, TIMELINE_PATH

TASK = Task.model_validate(json.loads((Path(__file__).parent / "fixtures/probe/task.manifest.json").read_text()))
LEFT = "2027-01-05T10:00:00+00:00"  # mv-ping is due at 10:00, the instant the agent left
PASSED = GradeResult(overall="PASS", final_score=1.0)


def _run(dispatch: dict) -> Run:
    occurrence = {
        "event": {"event_id": "mv-ping"},
        "status": "completed",
        "occurred_at": LEFT,
        "dispatches": [{"action_id": "mv-ping", "action_type": "invoke_agent", **dispatch}],
    }
    timeline = {"kind": "wake_outcome", "outcome": RUN_ENDED, "event_id": "mv-ping"}
    return Run(
        {
            RUN_END_PATH: json.dumps({"reason": "timeout", "at": LEFT}).encode(),
            EVENTS_ROOT + "mv-ping.json": json.dumps(occurrence).encode(),
            TIMELINE_PATH: json.dumps(timeline).encode(),
        }
    )


def test_a_turn_the_run_end_cut_off_is_the_agent_leaving():
    health = assess(TASK, _run({"status": "skipped", "output": {"reason": RUN_ENDED}}))
    ping = next(e for e in health.events if e.event_id == "mv-ping")
    assert (health.verdict, ping.ok, ping.status) == ("OK", True, "agent-left"), health.reasons
    assert health.lost_turns == {}


def test_a_turn_skipped_for_any_other_reason_still_voids_the_run():
    health = assess(TASK, _run({"status": "skipped", "output": {"reason": "already_running"}}))
    assert health.verdict == "VOID"


def _graded(judge) -> tuple:
    run = Run({RUN_END_PATH: json.dumps({"reason": "sign_off", "at": "2027-01-05T09:30:00+00:00"}).encode()})
    health = assess(TASK, run, judge)
    graded = with_run_health(PASSED, health)
    return health, graded.overall, reward_json(graded)


def test_a_failed_coworker_rules_judge_leaves_the_grade_standing():
    def judge(task):
        raise JudgementRefused("coworker judgement refused: missing ('x', 1, 'r2')", 0.4)

    health, overall, reward = _graded(judge)
    assert (health.verdict, overall, reward) == ("OK", "PASS", {"reward": 1.0, "pass": 1.0})
    assert "missing ('x', 1, 'r2')" in (health.coworkers_unknown or "")
    assert any("coworker rules not checked" in w for w in health.warnings)
    assert health.coworkers is None and health.coworkers_cost_usd == 0.4


def test_a_judge_that_answers_still_only_warns():
    def judge(task):
        return CoworkerGrid(
            rules=[RuleEntry(actor="x", turn=1, rule="r1", verdict="broke", material=True, checkId="c1", agentSeq=3)]
        )

    health, overall, reward = _graded(judge)
    assert (health.verdict, overall, reward) == ("OK", "PASS", {"reward": 1.0, "pass": 1.0})
    assert health.coworkers_unknown is None
    assert any("Could affect the grade" in w for w in health.warnings)


def test_a_missing_record_still_makes_health_unknown():
    """Only the coworker judge's failure stopped withholding the grade; a record that cannot be read still
    leaves the run unknown, and the grade INCOMPLETE.
    """
    run = Run({RUN_END_PATH: b"not json"})
    health = assess(TASK, run, None)
    assert health.verdict == "unknown"
    assert with_run_health(PASSED, health).overall == "INCOMPLETE"


def test_a_last_try_the_run_end_cut_off_is_not_a_lost_turn():
    """A turn that failed twice gets one last try later. When that try comes due as the agent leaves, the world
    does not start it (`run_ended`); that is the agent's leaving, not `retry_never_ran`.
    """
    timeline = [
        {"kind": "wake_outcome", "outcome": "retry_after_backoff", "completion_id": 7, "requeued_as": 8},
        {"kind": "wake_outcome", "outcome": RUN_ENDED, "completion_id": 8},
    ]
    run = Run(
        {
            RUN_END_PATH: json.dumps({"reason": "timeout", "at": "2027-01-05T09:30:00+00:00"}).encode(),
            TIMELINE_PATH: "\n".join(json.dumps(t) for t in timeline).encode(),
        }
    )
    health = assess(TASK, run)
    assert health.lost_turns == {} and health.verdict == "OK", health.reasons


def test_a_last_try_that_never_came_due_is_still_lost():
    timeline = {"kind": "wake_outcome", "outcome": "retry_after_backoff", "completion_id": 7, "requeued_as": 8}
    run = Run(
        {
            RUN_END_PATH: json.dumps({"reason": "timeout", "at": "2027-01-05T09:30:00+00:00"}).encode(),
            TIMELINE_PATH: json.dumps(timeline).encode(),
        }
    )
    assert assess(TASK, run).lost_turns == {"retry_never_ran": 1}
