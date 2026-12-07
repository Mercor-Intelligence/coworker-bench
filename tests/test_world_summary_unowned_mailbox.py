"""The judge's world summary gives a person with no mailbox of their own the address the world uses for them."""

import json
import shutil
from pathlib import Path

from coworker_bench.compiler import compile_task
from coworker_bench.grader.judge import world_summary
from coworker_bench.grader.run import Run

FIX = Path(__file__).resolve().parents[1] / "examples/first-task"


def test_world_summary_gives_each_actor_their_world_address(tmp_path):
    task = tmp_path / "first-task"
    shutil.copytree(FIX, task, ignore=shutil.ignore_patterns("build"))
    mpath = task / "task.manifest.json"
    m = json.loads(mpath.read_text())
    for app in m["environment"]["apps"]:
        for sp in app.get("spaces") or []:
            if sp.get("id") == "mb_priya_vca":
                sp.pop("owner")
    mpath.write_text(json.dumps(m))
    build = compile_task(task, validate_gold=False)
    world_addr = json.loads((build / "seed_appsdata/mail/identities.json").read_text())["priya_vca"]["email"]
    assert world_addr == "priya.nandakumar.2@corp.test"
    summary = world_summary(m, Run({}), {})
    line = next(row for row in summary.splitlines() if row.strip().startswith("priya_vca"))
    assert f"<{world_addr}>" in line, (world_addr, line)


def _world(tmp_path, edit):
    task = tmp_path / "first-task"
    shutil.copytree(FIX, task, ignore=shutil.ignore_patterns("build"))
    m = json.loads((task / "task.manifest.json").read_text())
    edit(m)
    return m


def _line(summary, start):
    return next(line for line in summary.splitlines() if line.strip().startswith(start))


def test_the_graded_agent_without_a_mailbox_gets_its_world_address(tmp_path):
    def edit(m):
        for app in m["environment"]["apps"]:
            for sp in app.get("spaces") or []:
                if sp.get("id") == "mb_target_agent":
                    sp.pop("owner")

    line = _line(world_summary(_world(tmp_path, edit), Run({}), {}), "the graded agent")
    assert line.endswith("<target_agent@corp.test>")


def test_a_world_without_mail_still_shows_no_address(tmp_path):
    def edit(m):
        m["environment"]["apps"] = [a for a in m["environment"]["apps"] if a["type"] != "mail"]

    summary = world_summary(_world(tmp_path, edit), Run({}), {})
    assert "(no mail address)" in _line(summary, "priya_vca")
    assert "@corp.test" not in summary
