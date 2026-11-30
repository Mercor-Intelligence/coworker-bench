"""`check` refuses a move or event whose trigger time plus its delay falls after the day ends."""

import json
import shutil
from pathlib import Path

from coworker_bench.check import main

ROOT = Path(__file__).resolve().parents[1]
SEND = {
    "tool": "mail_server_send_mail",
    "args": {"input": {"to_email": "robin.ashby@larkspur.example", "subject": "Hi", "body": "Hi"}},
}


def _task(tmp_path, edit):
    task = tmp_path / f"first-task-{len(list(tmp_path.iterdir()))}"
    shutil.copytree(ROOT / "examples/first-task", task, ignore=shutil.ignore_patterns("build"))
    m = json.loads((task / "task.manifest.json").read_text())
    edit(m, next(a for a in m["actors"] if a["id"] == "dana_vca"))
    (task / "task.manifest.json").write_text(json.dumps(m, indent=2))
    return task


def _run(tmp_path, edit):
    return main([str(_task(tmp_path, edit)), "--level", "static"])


def _move(at, delay, action_delay=None):
    action = {**SEND, **({"delaySeconds": action_delay} if action_delay is not None else {})}

    def edit(m, dana):
        dana["vca"]["moves"] = [
            {"id": "mv-dana-approval", "trigger": {"at": at}, "delaySeconds": delay, "say": {"action": action}}
        ]

    return edit


def test_control_the_trigger_after_the_end_is_refused(tmp_path):
    assert _run(tmp_path, _move("2027-03-10T11:00:00-05:00", 0)) != 0


def test_control_a_late_trigger_with_a_short_delay_passes(tmp_path):
    assert _run(tmp_path, _move("2027-03-09T16:59:00-05:00", 60)) == 0


def test_a_move_trigger_plus_its_delay_after_the_end_is_refused(tmp_path):
    assert _run(tmp_path, _move("2027-03-09T16:59:00-05:00", 7200)) != 0


def test_a_say_action_delay_after_the_end_is_refused(tmp_path):
    assert _run(tmp_path, _move("2027-03-09T16:59:00-05:00", 0, action_delay=7200)) != 0


def test_the_two_move_delays_add_up(tmp_path):
    assert _run(tmp_path, _move("2027-03-09T16:00:00-05:00", 2000, action_delay=2000)) != 0
    assert _run(tmp_path, _move("2027-03-09T16:00:00-05:00", 900, action_delay=900)) == 0


def test_an_event_action_delay_after_the_end_is_refused(tmp_path):
    def late(delay):
        def edit(m, dana):
            m["environment"]["events"] = [
                {
                    "id": "ev-late",
                    "source": "Facilities",
                    "trigger": {"at": "2027-03-09T16:59:00-05:00"},
                    "action": {**SEND, "delaySeconds": delay},
                }
            ]

        return edit

    assert _run(tmp_path, late(7200)) != 0
    assert _run(tmp_path, late(60)) == 0
