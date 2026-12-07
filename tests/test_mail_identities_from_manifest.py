"""Mail identities come from the manifest: compile writes them, and `check` fails a seeded file that disagrees."""

import json
import shutil
from pathlib import Path

import pytest

from coworker_bench.check import check_task
from coworker_bench.compiler import compile_task
from coworker_bench.compiler.mail_directory import IDENTITIES_PATH
from coworker_bench.task.identity import DEFAULT_TA_NAME

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "first-task"
PROBE = REPO / "tests" / "fixtures" / "probe"
# The example's mailboxes and the address each person must be listed under.
EXAMPLE_ADDRESSES = {
    "target_agent": "robin.ashby@larkspur.example",
    "dana_vca": "dana.whitlow@copperleaf.example",
    "priya_vca": "priya.nandakumar@larkspur.example",
    "owen_vca": "owen.castellanos@larkspur.example",
}


def _variant(tmp_path, change):
    task = tmp_path / "task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    path = task / IDENTITIES_PATH
    data = {actor_id: {"email": email} for actor_id, email in EXAMPLE_ADDRESSES.items()}
    change(data)
    path.write_text(json.dumps(data, indent=2))
    return [f for f in check_task(task, "manifest") if f.severity == "error"]


def test_the_example_agrees_with_its_manifest(tmp_path):
    assert _variant(tmp_path, lambda d: None) == []


@pytest.mark.parametrize(
    "change, said",
    [
        (
            lambda d: d.pop("target_agent"),
            "target_agent owns the mailbox robin.ashby@larkspur.example but is not listed",
        ),
        (
            lambda d: d["priya_vca"].update(email="pn@larkspur.example"),
            "priya_vca is listed as pn@larkspur.example, but their mailbox in the manifest is "
            "priya.nandakumar@larkspur.example",
        ),
        (lambda d: d.update(marcus={"email": "marcus@larkspur.example"}), "marcus owns no mailbox in the manifest"),
    ],
)
def test_a_seeded_file_that_disagrees_is_an_error(tmp_path, change, said):
    errors = _variant(tmp_path, change)
    assert [f.kind for f in errors] == ["mail-identity-unreadable"]
    assert said in errors[0].message


def test_compile_writes_the_identities_from_the_manifest(tmp_path):
    task = tmp_path / "probe"
    shutil.copytree(PROBE, task, ignore=shutil.ignore_patterns("build"))
    build = compile_task(task, validate_gold=False)
    assert json.loads((build / IDENTITIES_PATH).read_text()) == {
        "chen_vca": {"name": "Chen Zhao", "email": "chen.zhao@probeworks.example"},
        "mira_vca": {"name": "Mira Okafor", "email": "mira.okafor@probeworks.example"},
        "target_agent": {"name": DEFAULT_TA_NAME, "email": "analyst@probeworks.example"},
        "uma_vca": {"name": "Uma Reyes", "email": "uma.reyes@probeworks.example"},
    }


def test_compile_keeps_the_examples_addresses(tmp_path):
    task = tmp_path / "task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    built = json.loads((compile_task(task, validate_gold=False) / IDENTITIES_PATH).read_text())
    assert {k: v["email"] for k, v in built.items()} == EXAMPLE_ADDRESSES


def test_a_shared_mailbox_member_with_no_mailbox_of_their_own_is_listed(tmp_path):
    """identities.json must list every member, not only mailbox owners. Chen, on probe-list but owning no
    mailbox, must be listed under the address the list delivers to, so the mail app shows Chen the probe-
    list mail that the coordinator wakes Chen for.
    """
    from coworker_bench.compiler.mail_directory import distribution_lists, mail_identities
    from coworker_bench.task.model import Task

    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    [mail] = [a for a in manifest["environment"]["apps"] if a["type"] == "mail"]
    mail["spaces"] = [s for s in mail["spaces"] if s.get("owner") != "chen_vca"]
    [shared] = [s for s in mail["spaces"] if s["id"] == "mb_probe_list"]
    shared["members"].append("chen_vca")
    task = Task.model_validate(manifest)
    identities = mail_identities(task)
    assert "chen_vca" in identities
    chen = identities["chen_vca"]["email"]
    assert chen in distribution_lists(task)["probe-list@probeworks.example"]
    assert identities["chen_vca"]["name"] == "Chen Zhao"
