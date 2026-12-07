"""An agent that stops without signing off (step cap, timeout) has left the run at the recorded run end."""

import json
from pathlib import Path

from coworker_bench.grader import health, judge
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import CALLS_PATH, RUN_END_PATH

FIX = Path(__file__).parent / "fixtures/probe/task.manifest.json"
STOPPED = "2027-01-05T10:00:00+00:00"
DUE = "2027-01-05T12:00:00+00:00"
ASKED = "ev_asked"


def _setup():
    manifest = json.loads(FIX.read_text())
    manifest["environment"]["events"] = [
        {
            "id": "ev_late",
            "source": "Facilities",
            "trigger": {"at": DUE},
            "content": "The office closes early today.",
            "surface": "probe_team",
        },
        {
            "id": ASKED,
            "source": "Facilities",
            "trigger": {"onAgentAction": {"does": "post"}},
            "content": "Thanks for the note.",
            "surface": "probe_team",
        },
    ]
    read = {
        "sequence": 1,
        "actor_id": "target_agent",
        "tool_name": "filesystem_server_list_files",
        "sim_time": "2027-01-05T09:30:00+00:00",
        "arguments": {},
        "error": None,
    }
    run = Run(
        {
            CALLS_PATH: json.dumps(read).encode(),
            RUN_END_PATH: json.dumps({"reason": "step_cap", "at": STOPPED}).encode(),
            ".apps_data/.coordinator/config/config.json": b"{}",
        }
    )
    return manifest, run


def test_health_says_the_event_was_not_due_before_the_agent_left():
    manifest, run = _setup()
    left = health.agent_left(run, {"reason": "step_cap", "at": STOPPED})
    findings = health.event_findings(Task.model_validate(manifest), run, left)
    assert [f for f in findings if f.event_id == "ev_late"] == []


def test_world_summary_agrees_the_agent_left_first():
    manifest, run = _setup()
    world = judge.world_summary(manifest, run, health.agent_ended([], run, manifest))
    line = next(line for line in world.splitlines() if "ev_late" in line)
    assert "[agent-ended]" in line, line


def test_an_act_the_agent_never_made_before_the_step_cap_is_agent_ended():
    manifest, run = _setup()
    assert health.triggers_cut_off(manifest, run) == {ASKED: "the agent's next post"}
    world = judge.world_summary(manifest, run, health.agent_ended([], run, manifest))
    line = next(line for line in world.splitlines() if ASKED in line)
    assert "[agent-ended]" in line, line
