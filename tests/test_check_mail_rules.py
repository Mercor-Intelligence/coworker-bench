"""`check` refuses a seeded mail the agent cannot see only because an address on it is undeclared."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from coworker_bench.check import check_task

FIRST_TASK = Path(__file__).resolve().parents[1] / "examples" / "first-task"
LIST = "pressroom@larkspur.example"
MAIL = f"""From MAILER-DAEMON Mon Mar  8 09:00:00 2027
From: Owen Castellanos <owen.castellanos@larkspur.example>
To: Press room <{LIST}>
Subject: Press 2 maintenance
Date: Mon, 08 Mar 2027 09:00:00 -0500
Message-ID: <press2-maintenance@larkspur.example>

Press 2 is down for maintenance until noon.

"""


def task_dir(tmp_path: Path, members: list[str] | None) -> Path:
    out = tmp_path / "task"
    shutil.copytree(FIRST_TASK, out, ignore=shutil.ignore_patterns("build"))
    mbox = out / "seed_appsdata" / "mail" / "inbox.mbox"
    mbox.write_text(mbox.read_text() + "\n" + MAIL)
    if members is not None:
        path = out / "task.manifest.json"
        manifest = json.loads(path.read_text())
        mail = next(a for a in manifest["environment"]["apps"] if a["type"] == "mail")
        mail["spaces"].append({"id": "mb_pressroom", "kind": "mailbox", "address": LIST, "members": members})
        path.write_text(json.dumps(manifest))
    return out


def mail_errors(path: Path) -> list:
    return [f for f in check_task(path, "static") if f.check == "mail" and f.severity == "error"]


def test_mail_to_an_undeclared_list_is_refused(tmp_path):
    [finding] = mail_errors(task_dir(tmp_path, None))
    assert finding.kind == "hidden-by-undeclared" and LIST in finding.message


def test_declaring_the_list_with_the_agent_clears_it(tmp_path):
    assert mail_errors(task_dir(tmp_path, ["target_agent", "owen_vca"])) == []
