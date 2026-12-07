"""The mail rule: a seeded mail the agent cannot see only because it names an address nobody declared.

hidden-by-undeclared  A seeded mail goes to an address that is no declared mailbox, list or offstage
                      person, and none of its To, Cc, Bcc or From is the agent's own mailbox or a
                      list the agent is on. The mail app shows the agent no such mail, so a group
                      address written into the seed (`all-staff@`, `support@`) hides the mail.
                      Declare the address as a mailbox space with the people on it, or address
                      the mail to someone who can see it.
"""

from __future__ import annotations

from email.utils import getaddresses
from pathlib import Path

from coworker_bench.check import Finding
from coworker_bench.compiler.mail_directory import distribution_lists
from coworker_bench.compiler.mail_seed import seed_mail
from coworker_bench.task.identity import address_for, declared_mail_addresses
from coworker_bench.task.loader import load_manifest
from coworker_bench.task.model import Task

TARGET = "target_agent"


def _addresses(message, *headers: str) -> set[str]:
    values = [str(v) for h in headers for v in (message.get_all(h) or [])]
    return {addr.strip().lower() for _, addr in getaddresses(values) if addr.strip()}


def lint_task(task: Task, task_dir: Path) -> list[Finding]:
    """Every mail-rule finding for `task`, whose seed is under `task_dir`."""
    if not any(app.type == "mail" for app in task.environment.apps):
        return []
    agent = address_for(task, TARGET).strip().lower()
    inbox = {agent} | {address for address, members in distribution_lists(task).items() if agent in members}
    declared = declared_mail_addresses(task)
    findings: list[Finding] = []
    for _, message in seed_mail(task_dir):
        if inbox & _addresses(message, "To", "Cc", "Bcc", "From"):
            continue
        undeclared = _addresses(message, "To", "Cc", "Bcc") - declared
        if not undeclared:
            continue
        findings.append(
            Finding(
                "mail",
                "error",
                "hidden-by-undeclared",
                str(message.get("Message-ID") or message.get("Subject") or "").strip(),
                f"the seeded mail {str(message.get('Subject') or '')!r} goes to {', '.join(sorted(undeclared))}, "
                f"which no mailbox space declares, and the agent is not on it, so the agent never sees it. "
                f"Declare each address as a mailbox space with the people on that list",
            )
        )
    return findings


def lint_file(manifest: Path) -> list[Finding]:
    """The mail-rule findings for the task file at `manifest` (it has already passed the manifest check)."""
    return lint_task(load_manifest(manifest), manifest.parent)
