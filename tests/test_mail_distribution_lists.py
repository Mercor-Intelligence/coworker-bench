"""Mail distribution lists, end to end, on the probe task's list."""

from __future__ import annotations

import json
import mailbox
import shutil
from email.message import EmailMessage
from pathlib import Path

import pytest

from coworker_bench.check import check_task
from coworker_bench.compiler import compile_task
from coworker_bench.compiler.coordinator import coord_trigger
from coworker_bench.compiler.mail_directory import distribution_lists
from coworker_bench.environment.coordinator.mail_recipients import resolve_recipients
from coworker_bench.grader.health import fires
from coworker_bench.harbor.package import render_package
from coworker_bench.task.model import Trigger

PROBE = Path(__file__).resolve().parent / "fixtures" / "probe"

ANALYST = "analyst@probeworks.example"
MIRA = "mira.okafor@probeworks.example"
CHEN = "chen.zhao@probeworks.example"
UMA = "uma.reyes@probeworks.example"
LIST = "probe-list@probeworks.example"

EVENT = "ev_uma_mailed"


def _manifest() -> dict:
    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    manifest["environment"]["events"] = [
        {
            "id": EVENT,
            "source": "Facilities",
            "trigger": {"onAgentAction": {"does": "mail", "to": UMA}},
            "content": "Uma has the list mail.",
            "surface": "probe_team",
        }
    ]
    return manifest


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    """The probe compiled, and packaged for Harbor: (build folder, package folder)."""
    root = tmp_path_factory.mktemp("lists")
    task = root / "probe"
    shutil.copytree(PROBE, task, ignore=shutil.ignore_patterns("build"))
    (task / "task.manifest.json").write_text(json.dumps(_manifest()))
    compile_task(task, validate_gold=False)
    return task / "build", render_package(task, root / "pk", snapshot="pinned").out_dir


@pytest.fixture
def mail_root(package, tmp_path, monkeypatch):
    """A mail data root holding the compiled directory and identities, and an empty mailbox."""
    build, _ = package
    root = tmp_path / "mail"
    root.mkdir()
    for name in ("directory.json", "identities.json"):
        shutil.copy(build / "seed_appsdata" / "mail" / name, root / name)
    (root / "inbox.mbox").touch()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    return root


def _store(root: Path, mail_id: str, sender: str, to: str) -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, "Q3 numbers"
    msg["Message-ID"], msg["Date"] = mail_id, "Tue, 05 Jan 2027 09:00:00 +0000"
    msg.set_content("Please check the Q3 numbers.")
    box = mailbox.mbox(str(root / "inbox.mbox"))
    box.add(msg)
    box.close()


def _stamp(caller: str, tool: str, **input) -> list[str] | None:
    return resolve_recipients(f"mail_server_{tool}", {"input": input}, caller)


def test_the_build_lists_the_list_and_its_members(package):
    build, _ = package
    directory = json.loads((build / "seed_appsdata" / "mail" / "directory.json").read_text())
    assert directory["lists"] == {LIST: [ANALYST, MIRA, UMA]}
    assert LIST in directory["addresses"]
    identities = json.loads((build / "seed_appsdata" / "mail" / "identities.json").read_text())
    assert {i: v["email"] for i, v in identities.items()} == {
        "target_agent": ANALYST,
        "mira_vca": MIRA,
        "chen_vca": CHEN,
        "uma_vca": UMA,
    }


def test_the_package_carries_the_lists_to_the_world_and_the_grader(package):
    build, out = package
    compiled = (build / "seed_appsdata" / "mail" / "directory.json").read_bytes()
    assert (out / "environment" / "world" / "seed" / "mail" / "directory.json").read_bytes() == compiled
    checks = json.loads((out / "tests" / "checks.json").read_text())
    assert distribution_lists(checks) == json.loads(compiled)["lists"]


def test_a_reply_on_a_list_mail_goes_where_the_mail_app_sends_it(package, mail_root):
    """Reply answers the sender (or, on one's own mail, its To); reply-all answers the sender, To and Cc minus
    the caller, so the list stays on it. tests/apps/test_mail.py holds the app to the same.
    """
    _store(mail_root, "<ask@probeworks.example>", MIRA, LIST)
    _store(mail_root, "<mine@probeworks.example>", ANALYST, LIST)
    ask, mine = {"original_mail_id": "<ask@probeworks.example>"}, {"original_mail_id": "<mine@probeworks.example>"}
    assert _stamp("target_agent", "reply_mail", **ask, body="ok") == [MIRA]
    assert _stamp("target_agent", "reply_all_mail", **ask, body="ok") == [MIRA, LIST]
    assert _stamp("target_agent", "reply_mail", **mine, body="ok") == [LIST]
    assert _stamp("uma_vca", "reply_mail", **mine, body="ok") == [ANALYST]
    assert _stamp("uma_vca", "reply_all_mail", **mine, body="ok") == [ANALYST, LIST]
    assert _stamp("uma_vca", "reply_all_mail", **ask, body="ok") == [MIRA, LIST]


def test_someone_off_the_list_cannot_reply_by_thread_to_a_list_mail(package, mail_root):
    _store(mail_root, "<mine@probeworks.example>", ANALYST, LIST)
    assert _stamp("chen_vca", "reply_all_mail", thread_id="<mine@probeworks.example>", body="ok") is None
    assert _stamp("uma_vca", "reply_all_mail", thread_id="<mine@probeworks.example>", body="ok") == [ANALYST, LIST]


def _list_call(recipients: list[str]) -> dict:
    return {
        "sequence": 1,
        "actor_id": "target_agent",
        "tool_name": "mail_server_send_mail",
        "error": None,
        "arguments": {"input": {}, "resolved_recipients": recipients},
    }


def test_the_world_and_the_grader_build_the_same_trigger_for_a_list_member(package):
    build, out = package
    config = json.loads((build / "coordinator_state" / "config" / "config.json").read_text())
    [world] = [e["trigger"] for e in config["events"] if e["event_id"] == EVENT]
    checks = json.loads((out / "tests" / "checks.json").read_text())
    [aa] = [e["trigger"]["onAgentAction"] for e in checks["environment"]["events"] if e["id"] == EVENT]
    graded = coord_trigger(Trigger.model_validate({"onAgentAction": aa}), None, distribution_lists(checks))
    assert graded.model_dump(mode="json", exclude_unset=True) == world
    assert fires(world, [_list_call([LIST])])
    assert fires(world, [_list_call([UMA])])
    assert not fires(world, [_list_call([CHEN])])


def _check(tmp_path: Path, edit) -> list[str]:
    task = tmp_path / "probe"
    shutil.copytree(PROBE, task, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((task / "task.manifest.json").read_text())
    edit(
        next(
            s
            for app in manifest["environment"]["apps"]
            if app["type"] == "mail"
            for s in app["spaces"]
            if s["id"] == "mb_probe_list"
        )
    )
    (task / "task.manifest.json").write_text(json.dumps(manifest))
    return [f.message for f in check_task(task, "manifest") if f.severity == "error"]


def test_check_accepts_the_probe_list(tmp_path):
    assert _check(tmp_path, lambda space: None) == []


def test_check_refuses_a_list_member_who_is_not_in_the_task(tmp_path):
    errors = _check(tmp_path, lambda space: space["members"].append("dana_vca"))
    assert any("mb_probe_list" in e and "unknown member(s): ['dana_vca']" in e for e in errors), errors


@pytest.mark.parametrize("address", [MIRA, MIRA.upper()])
def test_check_refuses_a_list_at_a_persons_own_address(tmp_path, address):
    """A list at Mira's own address would show her private mail to every list member and wake them for it, so
    the task is refused.
    """
    errors = _check(tmp_path, lambda space: space.update(address=address))
    assert any("mb_probe_list" in e and "mb_mira_vca" in e for e in errors), errors
