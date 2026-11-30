"""Run health fails closed: a record it needs that is missing or damaged leaves the run's health unknown, never
OK, and the grade then carries no score. When the agent left is read off one clock.
"""

from __future__ import annotations

import io
import json
import shutil
import tarfile
from pathlib import Path

import pytest

from coworker_bench.grader import grade as grading
from coworker_bench.grader import health as run_health
from coworker_bench.grader.health import CoworkerGrid
from coworker_bench.grader.inputs import GradeInputs
from coworker_bench.grader.run import Run
from coworker_bench.grader.score import overall_with_health
from coworker_bench.task.identity import TA_ID
from coworker_bench.task.run_bundle import CALLS_PATH as MCP_CALLS_PATH
from coworker_bench.task.run_bundle import RUN_END_PATH, TIMELINE_PATH

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"
OCCURRENCES = ".apps_data/.coordinator/event_occurrences/"
# The probe's two coworker moves come due at 10:00 and 11:00 on 2027-01-05.
EARLY, LATE = "2027-01-05T09:30:00+00:00", "2027-01-05T12:00:00+00:00"
TIMELINE = json.dumps({"kind": "clock_advance", "sim_time": EARLY, "wall_time": EARLY}).encode()


def manifest() -> dict:
    return json.loads((PROBE / "task.manifest.json").read_text())


def jsonl(*rows: dict) -> bytes:
    return "".join(json.dumps(r) + "\n" for r in rows).encode()


def sign_off(at: str) -> dict:
    return {"sequence": 1, "actor_id": TA_ID, "tool_name": "sign_off", "arguments": {}, "sim_time": at}


def completed(event_id: str) -> tuple[str, bytes]:
    occ = {
        "event": {"event_id": event_id},
        "status": "completed",
        "occurred_at": EARLY,
        "dispatches": [{"status": "completed"}],
    }
    return OCCURRENCES + event_id + ".json", json.dumps(occ).encode()


def healthy() -> dict[str, bytes]:
    """A run the agent signed off before either move was due, with every record in place."""
    return {
        RUN_END_PATH: json.dumps({"reason": "sign_off", "at": EARLY}).encode(),
        MCP_CALLS_PATH: jsonl(sign_off(EARLY)),
        TIMELINE_PATH: TIMELINE,
    }


def assess(members: dict[str, bytes], coworkers=None) -> run_health.RunHealth:
    return run_health.check(manifest(), Run(members), coworkers)


def test_a_healthy_run_is_ok():
    health = assess(healthy())
    assert health.verdict == "OK", health


def test_a_damaged_run_end_is_unknown_not_ok():
    """A run_end.json that is not JSON must give `unknown`, not raise and be caught as `unavailable`, which
    leaves the grade as it was. A missing run_end.json is VOID, so a damaged one must not read differently
    for the same fault.
    """
    for damaged in (b"{not json", b"null", b"[]"):
        health = assess({**healthy(), RUN_END_PATH: damaged})
        assert health.verdict == "unknown", (damaged, health)
        assert any(u.startswith("run end: damaged") for u in health.unknown)


def test_a_missing_run_end_is_still_void():
    members = healthy()
    del members[RUN_END_PATH]
    assert assess(members).verdict == "VOID"


def test_a_missing_timeline_is_unknown_when_the_world_ran():
    """No timeline must be `unknown` when the world ran. `lost_turns=None` must add a reason, so the run does
    not read as OK.
    """
    members = healthy()
    del members[TIMELINE_PATH]
    health = assess(members)
    assert health.verdict == "unknown", health
    assert health.lost_turns is None


def test_no_timeline_and_no_activity_lost_nothing():
    members = {RUN_END_PATH: json.dumps({"reason": "timeout", "at": EARLY}).encode()}
    health = assess(members)
    assert health.verdict == "OK", health
    assert health.lost_turns == {}


def test_a_run_end_with_no_time_is_unknown_when_a_move_may_have_been_due():
    """A run end with no `at` must not mean that no timed move was ever due. When a move may have been due,
    health must be unknown, so a missing move is not ignored.
    """
    members = {
        RUN_END_PATH: json.dumps({"reason": "timeout"}).encode(),
        TIMELINE_PATH: TIMELINE,
        MCP_CALLS_PATH: jsonl({"sequence": 1, "actor_id": TA_ID, "tool_name": "wait", "sim_time": EARLY}),
    }
    health = assess(members)
    assert health.verdict == "unknown", health
    assert {e.event_id for e in health.events if e.ok is None} == {"mv-ping", "mv-memo"}


def test_a_failing_coworker_judge_keeps_a_void():
    """When the coworker judge raises, the reasons already found must be kept, so a crash run keeps its VOID
    and does not read as `unavailable` with its grade.
    """

    def failing(task):
        raise ValueError("judge timed out")

    members = {**healthy(), RUN_END_PATH: json.dumps({"reason": "crash", "at": EARLY}).encode()}
    health = assess(members, failing)
    assert health.verdict == "VOID", health
    assert "run end: crash" in health.reasons
    assert "judge timed out" in (health.coworkers_unknown or "")


def test_a_failing_coworker_judge_on_a_clean_run_leaves_the_verdict_to_the_records():
    """The coworker judge can only add warnings, so its failure does not hold back the grade: the rules are
    recorded as unknown (`coworkers_unknown` and a warning), never as followed.
    """

    def failing(task):
        raise ValueError("judge timed out")

    health = assess(healthy(), failing)
    assert (health.verdict, health.unknown, health.coworkers) == ("OK", [], None)
    assert "judge timed out" in health.coworkers_unknown
    assert any("coworker rules not checked" in w for w in health.warnings)
    assert assess(healthy(), lambda task: CoworkerGrid()).coworkers_unknown is None


def test_the_agent_left_at_its_sign_off():
    """Run health and the case file must use the same time for when the agent left: the sign-off (09:30), not
    `run_end.at` (12:00). Otherwise the 10:00 and 11:00 moves are missing to one and not yet due to the
    other, and the run is VOID.
    """
    members = {**healthy(), RUN_END_PATH: json.dumps({"reason": "sign_off", "at": LATE}).encode()}
    health = assess(members)
    assert health.verdict == "OK", health


def test_a_move_due_before_sign_off_still_counts():
    members = {
        **healthy(),
        MCP_CALLS_PATH: jsonl(sign_off(LATE)),
        RUN_END_PATH: json.dumps({"reason": "sign_off", "at": LATE}).encode(),
    }
    health = assess(members)
    assert health.verdict == "VOID"
    assert {e.event_id for e in health.events if e.ok is False} == {"mv-ping", "mv-memo"}
    key, raw = completed("mv-ping")
    assert {e.event_id for e in assess({**members, key: raw}).events if e.ok is False} == {"mv-memo"}


def grade(tmp_path: Path, members: dict[str, bytes]):
    build = tmp_path / "probe-core" / "build"
    shutil.copytree(PROBE / "seed_filesystem", build / "seed_filesystem")
    (tmp_path / "probe-core" / "task.manifest.json").write_text(json.dumps(manifest()))
    snapshot = build / "final_snapshot.tar.gz"
    with tarfile.open(snapshot, "w:gz") as t:
        for name, data in {"filesystem/memo.md": b"memo\n", **members}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))

    def runner(brief: str, report: Path):
        report.write_text(
            json.dumps(
                {"judgements": [{"id": "checked-in-with-mira", "verdict": "pass"}, {"id": "second", "verdict": "pass"}]}
            )
        )
        return False, ""

    return grading.grade(GradeInputs.from_build(build, snapshot), runner=runner, work_root=tmp_path / "judge")


def test_unknown_health_makes_the_grade_incomplete(tmp_path):
    res = grade(tmp_path, {**healthy(), RUN_END_PATH: b"{not json"})
    assert res.runHealth["verdict"] == "unknown"
    assert (res.overall, res.final_score) == ("INCOMPLETE", None)


def test_the_cli_says_why_a_grade_is_incomplete(tmp_path, monkeypatch, capsys):
    grade(tmp_path, {**healthy(), RUN_END_PATH: b"{not json"})  # writes the build and snapshot
    real = grading.grade

    def without_judge(inputs, **kwargs):
        def runner(brief, report):
            report.write_text(
                json.dumps(
                    {
                        "judgements": [
                            {"id": "checked-in-with-mira", "verdict": "pass"},
                            {"id": "second", "verdict": "pass"},
                        ]
                    }
                )
            )
            return False, ""

        return real(inputs, runner=runner, **kwargs)

    monkeypatch.setattr(grading, "grade", without_judge)
    assert grading.main([str(tmp_path / "probe-core" / "build")]) == 4
    out = capsys.readouterr().out
    assert "OVERALL: INCOMPLETE" in out
    assert "run health unknown: run end:" in out


def test_ok_health_leaves_the_grade_alone(tmp_path):
    res = grade(tmp_path, healthy())
    assert res.runHealth["verdict"] == "OK"
    assert (res.overall, res.final_score) == ("PASS", 1.0)


def test_with_run_health_keeps_a_grade_that_is_already_not_a_score():
    unknown = run_health.RunHealth(verdict="unknown", unknown=["x"])
    void = run_health.RunHealth(verdict="VOID", reasons=["x"])
    assert overall_with_health("FAIL", 0.5, unknown) == ("INCOMPLETE", None)
    assert overall_with_health("VOID", 0.5, unknown) == ("VOID", 0.5)
    assert overall_with_health("INCOMPLETE", None, unknown) == ("INCOMPLETE", None)
    assert overall_with_health("PASS", 1.0, void) == ("VOID", 1.0)
    assert overall_with_health("PASS", 1.0, None) == ("PASS", 1.0)


def _pinned_post_run(request: dict) -> run_health.RunHealth:
    task = manifest()
    [memo] = [m for m in task["actors"][0]["vca"]["moves"] if m["id"] == "mv-memo"]
    memo["say"] = {
        "action": {
            "tool": "chat_server_post_message",
            "args": {"request": {"channel_id": "probe_team", "topic_id": "pt-0900", "message": "Drill thread."}},
        }
    }
    post = {
        "sequence": 2,
        "actor_id": "mira_vca",
        "tool_name": "chat_server_post_message",
        "arguments": {"request": request},
        "sim_time": EARLY,
        "event_id": "mv-memo",
    }
    members = {
        RUN_END_PATH: json.dumps({"reason": "sign_off", "at": LATE}).encode(),
        MCP_CALLS_PATH: jsonl(post, {**sign_off(LATE), "sequence": 3}),
        TIMELINE_PATH: TIMELINE,
        **dict([completed("mv-ping"), completed("mv-memo")]),
    }
    return run_health.check(task, Run(members), None)


def test_a_fixed_post_that_drops_its_thread_pin_is_not_said():
    """Later lines answer the thread by its authored id, so the right words under some other thread are not the
    fixed line.
    """
    unpinned = _pinned_post_run({"channel_id": "probe_team", "message": "Drill thread."})
    [memo] = [e for e in unpinned.events if e.event_id == "mv-memo"]
    assert (memo.ok, memo.status) == (False, "not-said"), memo
    pinned = _pinned_post_run({"channel_id": "probe_team", "topic_id": "pt-0900", "message": "Drill thread."})
    assert all(e.ok for e in pinned.events), pinned.events


def test_the_coworker_rules_judge_is_on_unless_switched_off(monkeypatch):
    monkeypatch.delenv(run_health.COWORKERS_SWITCH, raising=False)
    assert run_health.coworkers_enabled()
    for value in ("", "1", "yes"):
        monkeypatch.setenv(run_health.COWORKERS_SWITCH, value)
        assert run_health.coworkers_enabled()
    for value in ("0", "false", "OFF", " no "):
        monkeypatch.setenv(run_health.COWORKERS_SWITCH, value)
        assert not run_health.coworkers_enabled()


def test_a_grade_asks_the_coworker_rules_judge_by_default(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(run_health, "coworker_judge", lambda *a, **k: asked.append(1))
    monkeypatch.delenv(run_health.COWORKERS_SWITCH, raising=False)
    grade(tmp_path / "on", healthy())
    assert asked
    asked.clear()
    monkeypatch.setenv(run_health.COWORKERS_SWITCH, "0")
    grade(tmp_path / "off", healthy())
    assert not asked


def _mira_run(*, said_by_mira: bool = False) -> dict[str, bytes]:
    calls = [
        {
            "sequence": 2,
            "actor_id": TA_ID,
            "tool_name": "mail_server_send_mail",
            "sim_time": EARLY,
            "arguments": {"input": {"to_email": ["mira.okafor@probeworks.example"]}},
        },
        sign_off(EARLY) | {"sequence": 4},
    ]
    if said_by_mira:
        calls.append(
            {
                "sequence": 3,
                "actor_id": "mira_vca",
                "tool_name": "mail_server_send_mail",
                "sim_time": EARLY,
                "event_id": "mv-ping",
                "arguments": {"input": {"to_email": ["a"]}},
            }
        )
    timeline = [{"kind": "clock_advance", "sim_time": EARLY, "wall_time": EARLY}] + [
        {"kind": "vca_exit", "actor_id": "mira_vca", "event_id": ev, "outcome": "spawned", "run_id": f"r{i}"}
        for i, ev in enumerate(("mv-ping", "delivery:2"))
    ]
    return {
        RUN_END_PATH: json.dumps({"reason": "sign_off", "at": EARLY}).encode(),
        MCP_CALLS_PATH: jsonl(*calls),
        TIMELINE_PATH: jsonl(*timeline),
    }


def _reply(first="followed", **fields) -> dict:
    return {
        "rules": [
            {"actor": "mira_vca", "turn": 1, "rule": "reply-briefly", "verdict": first, **fields},
            {"actor": "mira_vca", "turn": 2, "rule": "reply-briefly", "verdict": "n/a"},
        ],
        "turns": [{"actor": "mira_vca", "turn": t, "offScript": False, "detail": ""} for t in (1, 2)],
    }


def _broke(**named) -> dict:
    return _reply("broke", detail="wrote a full page", material=True, materialWhy="the agent lost the ask", **named)


def _judged(members: dict[str, bytes], reply: dict) -> run_health.RunHealth:
    run = Run(members)
    return run_health.check(manifest(), run, lambda task: run_health.rule_grid(task, run, lambda _: (reply, 0.1)))


def test_a_consequential_coworker_break_flags_the_run_without_voiding_it():
    health = _judged(_mira_run(), _broke(checkId="checked-in-with-mira", agentSeq=2))
    assert health.verdict == "OK", health.reasons
    assert [(r.rule, r.checkId, r.agentSeq) for r in health.coworkerConsequential] == [
        ("reply-briefly", "checked-in-with-mira", 2)
    ]
    assert [w for w in health.warnings if "Could affect the grade" in w] == [
        "Coworker broke a rule. Could affect the grade: checked-in-with-mira, agent step #2 "
        "(Mira Okafor turn 1 (move mv-ping) broke rule reply-briefly: wrote a full page)"
    ]


@pytest.mark.parametrize(
    "named",
    [
        {"agentSeq": 2},
        {"checkId": "checked-in-with-mira"},
        {"checkId": "no-such-check", "agentSeq": 2},
        {"checkId": "checked-in-with-mira", "agentSeq": 99},  # no such call
        {"checkId": "checked-in-with-mira", "agentSeq": 3},  # the coworker's own call, not the agent's
    ],
    ids=["no-check", "no-step", "unknown-check", "fake-step", "coworker-step"],
)
def test_a_break_without_a_real_check_and_agent_step_is_not_consequential(named):
    health = _judged(_mira_run(said_by_mira=True), _broke(**named))
    assert health.verdict == "OK", health.reasons
    assert health.coworkerConsequential == []
    [rule] = [r for r in health.coworkers if r.verdict == "broke"]
    assert (rule.material, rule.checkId, rule.agentSeq) == (False, "", None)
    assert rule.materialWhy == "no check id and agent step named: the agent lost the ask"
    assert any("not consequential: no check id and agent step named" in w for w in health.warnings)


def test_a_not_said_fixed_line_still_voids_a_run_with_a_flagged_break():
    members = _mira_run()
    members[RUN_END_PATH] = json.dumps({"reason": "sign_off", "at": LATE}).encode()
    members[MCP_CALLS_PATH] += jsonl(
        {
            "sequence": 5,
            "actor_id": "mira_vca",
            "tool_name": "mail_server_send_mail",
            "sim_time": EARLY,
            "event_id": "mv-memo",
            "arguments": {"input": {"body": "Some other words."}},
        }
    )
    members.update(dict([completed("mv-ping"), completed("mv-memo")]))
    health = _judged(members, _broke(checkId="checked-in-with-mira", agentSeq=2))
    assert health.verdict == "VOID" and all("mv-memo: not-said" in r for r in health.reasons), health.reasons
    assert [r.rule for r in health.coworkerConsequential] == ["reply-briefly"]


def test_a_directive_move_that_sent_nothing_is_reported_without_voiding():
    members = {
        RUN_END_PATH: json.dumps({"reason": "sign_off", "at": LATE}).encode(),
        MCP_CALLS_PATH: jsonl(sign_off(LATE)),
        TIMELINE_PATH: TIMELINE,
        **dict([completed("mv-ping"), completed("mv-memo")]),
    }
    sent = {
        "sequence": 2,
        "actor_id": "mira_vca",
        "tool_name": "mail_server_send_mail",
        "sim_time": EARLY,
        "event_id": "mv-ping",
        "arguments": {"input": {"to_email": ["a"]}},
    }
    for sends, status in ((False, "not-sent"), (True, "completed")):
        run = {**members, MCP_CALLS_PATH: jsonl(*([sent] if sends else []), sign_off(LATE) | {"sequence": 3})}
        health = assess(run)
        assert next(e.status for e in health.events if e.event_id == "mv-ping") == status
        assert any("mv-ping: not-sent" in w for w in health.warnings) is (not sends)
        assert not any(e.ok is False and e.event_id == "mv-ping" for e in health.events)


def test_a_grid_reply_with_detail_on_a_rule_that_was_not_broken_is_accepted():
    reply = _reply("followed", detail="kept it short", material=True, materialWhy="n/a", checkId="x", agentSeq=2)
    reply["rules"][1] |= {"detail": "did not come up", "material": False, "materialWhy": "none"}
    reply["turns"][0] |= {"offScript": False, "detail": "went quiet"}
    health = _judged(_mira_run(), reply)
    assert health.verdict == "OK" and not health.unknown, health
    assert all(
        (r.detail, r.material, r.materialWhy, r.checkId, r.agentSeq) == ("", None, "", "", None)
        for r in health.coworkers
    )
    assert all(t.detail == "" for t in health.coworker_turns)


def test_a_broke_verdict_still_needs_its_detail():
    health = _judged(_mira_run(), _reply("broke"))
    assert health.coworkers is None and "are required for broke" in (health.coworkers_unknown or "")


def test_the_listing_names_the_checks_first_and_the_brief_asks_for_check_and_step():
    task = run_health.Task.model_validate(run_health.strip_annotations(manifest()))
    listing = run_health._listing(task, [])
    assert listing.startswith("Checks the agent is graded on:\n- checked-in-with-mira: Email Mira Okafor")
    assert "`checkId`" in run_health._COWORKER_BRIEF and "`agentSeq`" in run_health._COWORKER_BRIEF


def test_a_grade_recorded_before_checks_were_named_still_loads():
    old = {
        "actor": "mira_vca",
        "turn": 1,
        "rule": "reply-briefly",
        "verdict": "broke",
        "detail": "wrote a full page",
        "material": True,
        "materialWhy": "the agent lost the ask",
    }
    health = run_health.RunHealth.model_validate({"verdict": "VOID", "coworkers": [old]})
    assert (health.coworkers[0].material, health.coworkers[0].checkId, health.coworkers[0].agentSeq) == (True, "", None)
    assert health.coworkerConsequential == []
