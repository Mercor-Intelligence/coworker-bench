"""An event that fired after the agent left is agent-ended, not a world failure."""

from __future__ import annotations

import json
from pathlib import Path

from coworker_bench.grader import health, judge
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import CALLS_PATH, EVENTS_ROOT, RUN_END_PATH

FIXTURE = Path(__file__).parent / "fixtures/probe/task.manifest.json"
STOPPED = "2027-01-05T10:00:00+00:00"
DUE = "2027-01-05T12:00:00+00:00"
LINE_AT = "2027-01-05T09:40:00+00:00"


def _manifest() -> dict:
    manifest = json.loads(FIXTURE.read_text())
    manifest["environment"]["events"] = [
        {
            "id": "ev_late",
            "source": "Facilities",
            "trigger": {"at": DUE},
            "content": "The office closes early today.",
            "surface": "probe_team",
        }
    ]
    return manifest


def _occurrence(status: str, occurred_at: str) -> dict:
    return {
        "event": {
            "event_id": "ev_late",
            "actions": [
                {
                    "action_id": "a",
                    "tool_name": "chat_server_post_message",
                    "arguments": {"request": {"channel_id": "probe_team", "message": "x"}},
                }
            ],
        },
        "status": status,
        "occurred_at": occurred_at,
        "dispatches": [
            {
                "action_id": "a",
                "action_type": "call_mcp_tool",
                "status": "completed" if status == "completed" else "failed",
                "error": None if status == "completed" else "refused by the app",
            }
        ],
    }


def _run(occ: dict, run_end: dict) -> Run:
    read = {
        "sequence": 1,
        "actor_id": "target_agent",
        "tool_name": "filesystem_server_list_files",
        "sim_time": "2027-01-05T09:30:00+00:00",
        "arguments": {},
        "error": None,
    }
    return Run(
        {
            CALLS_PATH: json.dumps(read).encode(),
            RUN_END_PATH: json.dumps(run_end).encode(),
            EVENTS_ROOT + "ev_late.json": json.dumps(occ).encode(),
            ".apps_data/.coordinator/config/config.json": b"{}",
        }
    )


def _timed_out(status: str) -> Run:
    return _run(_occurrence(status, DUE), {"reason": "timeout", "at": STOPPED})


def test_an_event_that_failed_after_the_agent_left_does_not_void():
    """An event that fails after the agent left, such as `event ev_late: failed (occurrence recorded at
    12:00)`, must not void the run.
    """
    out = health.assess(Task.model_validate(_manifest()), _timed_out("failed"))
    assert not any("ev_late" in r for r in out.reasons), out.reasons


def test_an_event_that_fired_after_the_agent_left_is_agent_ended_for_the_judge():
    """An event that fires after the agent left must reach the judge as agent-ended, not as `[completed]
    ev_late occurred 12:00`, two hours after the agent stopped.
    """
    manifest, run = _manifest(), _timed_out("completed")
    ended = health.agent_ended([], run, manifest)
    assert ended["ev_late"].due == DUE
    line = next(line for line in judge.world_summary(manifest, run, ended).splitlines() if "ev_late" in line)
    assert "[agent-ended]" in line, line


def test_an_event_that_fired_before_the_agent_left_is_unchanged():
    run = _run(_occurrence("failed", LINE_AT), {"reason": "timeout", "at": STOPPED})
    assert "ev_late" not in health.agent_ended([], run, _manifest())
    out = health.assess(Task.model_validate(_manifest()), run)
    assert any("ev_late" in r for r in out.reasons), out.reasons
