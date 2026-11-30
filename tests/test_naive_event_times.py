"""An event time written without a UTC offset is read as UTC, the way the world's clock reads it."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from coworker_bench.grader.health import agent_ended, event_findings
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task
from coworker_bench.task.run_bundle import CALLS_PATH

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SIGNED_OFF = "2025-01-06T10:00:00+00:00"


@pytest.mark.parametrize("due", ["2025-01-06T12:00:00+00:00", "2025-01-06T12:00:00"])
def test_an_event_due_after_sign_off_is_agent_ended(due):
    """A time without an offset must not be dropped. An event due after sign-off must read as agent-ended, not
    as never fired (the run going VOID, or the judge being told the world broke).
    """
    sign_off = {"sequence": 1, "actor_id": "target_agent", "tool_name": "sign_off", "sim_time": SIGNED_OFF}
    run = Run({CALLS_PATH: json.dumps(sign_off).encode()})
    manifest = {"environment": {"events": [{"id": "ev_late", "trigger": {"at": due}}]}}
    ended = agent_ended([], run, manifest)
    assert ended["ev_late"].due == due


@pytest.mark.parametrize("at", ["2027-01-05T10:00:00+00:00", "2027-01-05T10:00:00"])
def test_an_event_due_before_the_end_that_never_fired_is_reported(at):
    """Run health must not drop a time without an offset. A due event that the world never recorded must be
    reported missing.
    """
    manifest = json.loads((FIXTURES / "probe" / "task.manifest.json").read_text())
    manifest["environment"]["events"] = [
        {
            "id": "ev_notice",
            "source": "Facilities",
            "trigger": {"at": at},
            "content": "The office closes early today.",
            "surface": "probe_team",
        }
    ]
    ended = datetime(2027, 1, 5, 17, tzinfo=UTC)
    findings = event_findings(Task.model_validate(manifest), Run({}), ended)
    assert [(f.event_id, f.status) for f in findings if f.event_id == "ev_notice"] == [("ev_notice", "missing")]
