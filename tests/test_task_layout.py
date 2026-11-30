"""A task folder has one layout: app stores under seed_appsdata/, one chat history shape, mailboxes owned by name."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from coworker_bench.check import check_task
from coworker_bench.compiler import compile_task
from coworker_bench.compiler.chat_seed import ChatHistoryError
from coworker_bench.task.identity import address_for
from coworker_bench.task.loader import load_manifest, parse_manifest

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"


def probe(tmp_path: Path, edit=None) -> Path:
    task_dir = tmp_path / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((task_dir / "task.manifest.json").read_text())
    if edit:
        edit(manifest)
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
    return task_dir


def test_compile_refuses_chat_history_in_chat_seed(tmp_path):
    task_dir = probe(tmp_path)
    (task_dir / "chat_seed").mkdir()
    shutil.move(task_dir / "seed_appsdata" / "chat" / "Groups", task_dir / "chat_seed" / "Groups")
    with pytest.raises(ValueError, match="chat_seed/"):
        compile_task(task_dir, build_dir=tmp_path / "build", validate_gold=False)


def test_compile_refuses_a_mailbox_on_the_agents_filesystem(tmp_path):
    """Compile must refuse mail under seed_filesystem/mail/, so it is not copied onto the agent's filesystem
    and moved into app data at boot.
    """
    task_dir = probe(tmp_path)
    (task_dir / "seed_filesystem" / "mail").mkdir()
    shutil.move(
        task_dir / "seed_appsdata" / "mail" / "inbox.mbox", task_dir / "seed_filesystem" / "mail" / "inbox.mbox"
    )
    with pytest.raises(ValueError, match=r"seed_filesystem/mail/inbox.mbox"):
        compile_task(task_dir, build_dir=tmp_path / "build", validate_gold=False)


def test_chat_history_is_a_messages_object(tmp_path):
    """Chat history must be a messages object. A bare list, a single message or a keyed map of messages must be
    refused.
    """
    task_dir = probe(tmp_path)
    history = task_dir / "seed_appsdata" / "chat" / "Groups" / "dm_mira" / "messages.json"
    history.write_text(json.dumps(json.loads(history.read_text())["messages"]))
    with pytest.raises(ChatHistoryError, match=r'expected {"messages"'):
        compile_task(task_dir, build_dir=tmp_path / "build", validate_gold=False)


def _no_owners(manifest):
    for app in manifest["environment"]["apps"]:
        for space in app.get("spaces") or []:
            space.pop("owner", None)


def test_a_mailbox_without_an_owner_is_nobodys_own(tmp_path):
    """With no `owner` anywhere in a task, a one-member mailbox must not be taken as that member's own."""
    task = load_manifest(probe(tmp_path, _no_owners) / "task.manifest.json")
    assert address_for(task, "mira_vca") != "mira.okafor@probeworks.example"


def test_check_names_a_sole_member_mailbox_without_an_owner(tmp_path):
    """With no `owner` anywhere, `check` must name a sole-member mailbox. Counting members must not decide
    whether it speaks up.
    """
    findings = check_task(probe(tmp_path, _no_owners), "manifest")
    identity = [f for f in findings if f.kind == "ambiguous-identity"]
    assert identity and "mira_vca" in " ".join(f.message for f in identity)


def test_gold_calls_are_read_as_written():
    """A gold without `callSchema` must have its calls read as written, not rewritten into the `{"input":
    {...}}` envelope.
    """
    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    flat = {"to_email": ["mira.okafor@probeworks.example"], "subject": "Drill", "body": "Done."}
    manifest["goldExecution"] = {
        "leaves": [
            {
                "id": "gold",
                "kind": "gold",
                "expected": {"overall": "PASS"},
                "target": [{"tool": "mail_server_send_mail", "args": dict(flat)}, {"tool": "sign_off", "args": {}}],
            }
        ]
    }
    task = parse_manifest(manifest)
    assert task.goldExecution.leaves[0].target[0].args == flat
