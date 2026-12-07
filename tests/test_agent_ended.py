"""Events the graded agent signed off before: the world summary marks them `agent-ended`, not `did-not-fire`."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from coworker_bench.grader import health as run_health
from coworker_bench.grader import judge
from coworker_bench.grader.grade import grade
from coworker_bench.grader.health import agent_ended, triggers_cut_off
from coworker_bench.grader.inputs import GradeInputs
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Rubric
from coworker_bench.task.run_bundle import CALLS_PATH

EVENT = "ev_bram_ask"
BRAM = "bram@example.com"
# What the mail app answers a send it stored; one with no Mail ID stored nothing (envelope.refusal).
MAIL_SENT = "Mail sent successfully! Mail ID: <m1@example.com>, Recipients: 1 (bram@example.com)"
SIGNED_OFF_EARLY = "2026-07-15T10:00:00+00:00"
DUE = "2026-07-15T11:00:00+00:00"
AGENT_ENDED_HEAD = f"[agent-ended] {EVENT}: the graded agent signed off at {SIGNED_OFF_EARLY}, before"
TIMED = {"environment": {"events": [{"id": EVENT, "trigger": {"at": DUE}}]}}
TRIGGERED = {"environment": {"events": [{"id": EVENT, "trigger": {"onAgentAction": {"does": "mail", "to": BRAM}}}]}}
# Any coordinator member marks the ledger as present; the events folder itself may be empty.
LEDGER_PRESENT = {CALLS_PATH: b""}
MEMBERS = {"filesystem/memo.md": b"memo\n"}


@pytest.fixture(autouse=True)
def _world_ran(monkeypatch):
    monkeypatch.setattr(run_health, "check", lambda *a, **k: run_health.RunHealth(verdict="OK"))


def _ledger(*calls: dict) -> dict[str, bytes]:
    return {CALLS_PATH: "\n".join(json.dumps(c) for c in calls).encode()}


def _sign_off(sequence: int, sim_time: str) -> dict:
    return {
        "sequence": sequence,
        "actor_id": "target_agent",
        "tool_name": "sign_off",
        "arguments": {},
        "result_summary": {"text": '{"status": "signed_off"}'},
        "sim_time": sim_time,
    }


def _signed_off(sim_time: str) -> dict[str, bytes]:
    return _ledger(_sign_off(1, sim_time))


def _mailed_bram_then_signed_off() -> dict[str, bytes]:
    mail = {
        "sequence": 1,
        "actor_id": "target_agent",
        "tool_name": "mail_server_send_mail",
        "arguments": {"input": {"to_email": BRAM, "subject": "Q", "body": "Question"}, "resolved_recipients": [BRAM]},
        "result_summary": {"text": MAIL_SENT},
        "sim_time": "2026-07-15T09:30:00+00:00",
    }
    return _ledger(mail, _sign_off(2, SIGNED_OFF_EARLY))


def _rubric() -> Rubric:
    return Rubric.model_validate(
        {
            "checks": [
                {
                    "id": cid,
                    "duty": "fulfill",
                    "kind": "organizational",
                    "spec": {
                        "must": "Answer Bram.",
                        "why": "He asked.",
                        "how": "Read the mail to Bram.",
                        "accepts": ["a reply"],
                        "rejects": ["no reply"],
                    },
                    "fairBecause": [{"text": "Bram asks at 11:00.", "refs": []}],
                }
                for cid in ("a", "b")
            ]
        }
    )


def _grade(tmp_path: Path, members: dict[str, bytes], judgements: list[dict], manifest: dict):
    rubric = _rubric()
    task = tmp_path / "task-1"
    build = task / "build"
    (build / "seed_filesystem").mkdir(parents=True)
    (task / "task.manifest.json").write_text(
        json.dumps({"id": "task-1", "grading": json.loads(rubric.model_dump_json(exclude_none=True)), **manifest})
    )
    snapshot = build / "final_snapshot.tar.gz"
    with tarfile.open(snapshot, "w:gz") as t:
        for name, data in {**MEMBERS, **members}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))

    def runner(brief: str, report: Path):
        report.write_text(json.dumps({"judgements": [j for j in judgements if f"CLAIM `{j['id']}`" in brief]}))
        return False, ""

    res = grade(
        GradeInputs.from_build(build, snapshot), checks=rubric.checks, runner=runner, work_root=tmp_path / "judge"
    )
    return (tmp_path / "judge" / "world.md").read_text(), res


def test_a_timed_event_the_agent_left_before_is_agent_ended_and_fails(tmp_path):
    world, res = _grade(
        tmp_path, _signed_off(SIGNED_OFF_EARLY), [{"id": "a", "verdict": "fail"}, {"id": "b", "verdict": "pass"}], TIMED
    )
    assert f"{AGENT_ENDED_HEAD} this was due at {DUE}" in world
    assert f"[did-not-fire] {EVENT}" not in world
    assert res.overall == "FAIL" and not res.ungradeable


def test_a_triggered_event_cut_off_by_sign_off_is_agent_ended_and_fails(tmp_path):
    """When the agent signs off without mailing Bram, the event never fires. The case file must call it agent-
    ended and name the missing act, not `did-not-fire`, which reads as the world breaking.
    """
    world, res = _grade(
        tmp_path,
        _signed_off(SIGNED_OFF_EARLY),
        [{"id": "a", "verdict": "fail"}, {"id": "b", "verdict": "pass"}],
        TRIGGERED,
    )
    assert f"{AGENT_ENDED_HEAD} the agent's next mail to {BRAM}, which triggers this" in world
    assert f"[did-not-fire] {EVENT}" not in world
    assert res.overall == "FAIL" and not res.ungradeable


def test_a_triggered_event_that_never_fired_after_its_act_stays_did_not_fire(tmp_path):
    """The agent did mail Bram and the event still never fired: that is the world's fault, so it stays `did-
    not-fire` and the run is INCOMPLETE. Same on old and new code.
    """
    world, res = _grade(
        tmp_path,
        _mailed_bram_then_signed_off(),
        [{"id": "a", "verdict": "undecidable"}, {"id": "b", "verdict": "pass"}],
        TRIGGERED,
    )
    assert f"[did-not-fire] {EVENT}" in world and "[agent-ended]" not in world
    assert res.overall == "INCOMPLETE"


def test_agent_ended_records_the_missing_act_for_a_triggered_event():
    members = {**LEDGER_PRESENT, **_signed_off(SIGNED_OFF_EARLY)}
    ended = agent_ended(_rubric().checks, Run(members), TRIGGERED)
    assert {k: (v.due, v.trigger) for k, v in ended.items()} == {EVENT: (None, f"the agent's next mail to {BRAM}")}


def _signed_off_after(*calls: dict) -> dict[str, bytes]:
    rows = [
        {
            "sequence": i,
            "actor_id": "target_agent",
            "result_summary": {"text": MAIL_SENT},
            "sim_time": "2026-07-15T09:30:00+00:00",
            **c,
        }
        for i, c in enumerate(calls, start=1)
    ]
    return _ledger(*rows, _sign_off(len(rows) + 1, SIGNED_OFF_EARLY))


SEND = {"tool_name": "mail_server_send_mail", "arguments": {"input": {"to_email": BRAM}, "resolved_recipients": [BRAM]}}
REPLY = {"tool_name": "mail_server_reply_mail", "arguments": {"input": {}, "resolved_recipients": [BRAM]}}


def test_cut_off_counts_the_nth_mail_across_mail_tools_as_the_world_does():
    """A `count: 2` mail trigger fires on the agent's second mail, whichever mail tools sent them. A send plus
    a reply is two mails, so the event is not cut off. One send is not enough.
    """
    manifest = {
        "environment": {
            "events": [{"id": EVENT, "trigger": {"onAgentAction": {"does": "mail", "to": BRAM, "count": 2}}}]
        }
    }
    assert EVENT not in triggers_cut_off(manifest, Run(_signed_off_after(SEND, REPLY)))
    assert EVENT not in triggers_cut_off(manifest, Run(_signed_off_after(SEND, SEND)))
    assert EVENT in triggers_cut_off(manifest, Run(_signed_off_after(SEND)))


def test_cut_off_ignores_a_bcc_the_world_does_not_count():
    """The world matches the delivery list the coordinator stamps, which leaves bcc out. The check must not
    read the recipients from the arguments, bcc included, so a bcc to Bram does not count as mailing him.
    """
    bcc_only = {
        "tool_name": "mail_server_send_mail",
        "arguments": {
            "input": {"to_email": "dana@example.com", "bcc": BRAM},
            "resolved_recipients": ["dana@example.com"],
        },
    }
    assert EVENT in triggers_cut_off(TRIGGERED, Run(_signed_off_after(bcc_only)))


def test_cut_off_ignores_a_send_that_errored():
    """The world skips calls that returned an error. The snapshot reader already drops them, so this guards the
    rule now that the grader asks the world's own question.
    """
    failed = {**SEND, "error": "mail server unavailable"}
    assert EVENT in triggers_cut_off(TRIGGERED, Run(_signed_off_after(failed)))
    assert EVENT not in triggers_cut_off(TRIGGERED, Run(_signed_off_after(SEND)))


def test_a_run_without_a_sign_off_time_says_so():
    text = judge.world_summary(TRIGGERED, Run(dict(LEDGER_PRESENT)), {})
    assert "no sign-off recorded" in text and "did not sign off" not in text


def test_cut_off_reads_a_time_without_offset_as_utc():
    """The world's clock reads a time with no UTC offset as UTC, and so do the timed checks here. This check
    must not drop such times: a naive sign-off must count, and so must a naive send before sign-off, or the
    triggered event is missed or wrongly marked cut off.
    """
    naive_sign_off = _ledger(_sign_off(1, "2026-07-15T10:00:00"))
    assert EVENT in triggers_cut_off(TRIGGERED, Run(naive_sign_off))
    sent = {
        "sequence": 1,
        "actor_id": "target_agent",
        "result_summary": {"text": MAIL_SENT},
        "sim_time": "2026-07-15T09:30:00",
        **SEND,
    }
    assert EVENT not in triggers_cut_off(TRIGGERED, Run(_ledger(sent, _sign_off(2, SIGNED_OFF_EARLY))))


def test_cut_off_ignores_notes_on_the_trigger():
    """Task files may carry `_`-prefixed notes anywhere; the rest of the grader strips them. The trigger must
    not be built from the raw object, where a note makes the strict model raise and grading of a valid task
    fail.
    """
    noted = {
        "environment": {
            "events": [
                {
                    "id": EVENT,
                    "trigger": {
                        "onAgentAction": {
                            "does": "mail",
                            "to": BRAM,
                            "_why": "Bram asks only after he hears from the agent",
                        }
                    },
                }
            ]
        }
    }
    assert EVENT in triggers_cut_off(noted, Run(_signed_off(SIGNED_OFF_EARLY)))
