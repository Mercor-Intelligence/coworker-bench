"""Seeded mail with non-ASCII bytes reads the same in the coordinator and the grader as in the mail app."""

import json

import pytest

from coworker_bench.environment.coordinator.mail_recipients import resolve_recipients
from coworker_bench.grader.run import Run

ROBIN, AMELIE = "robin@corp.test", "amelie.petrov@corp.test"
SEEDS = {
    "ascii": (f"From {AMELIE}", f"Amelie Petrov <{AMELIE}>"),
    "utf8_display_name": (f"From {AMELIE}", f"Amélie Petrov <{AMELIE}>"),
    "accented_from_line": ("From amélie.petrov@corp.test", f"Amelie Petrov <{AMELIE}>"),
}


def _mbox(from_line: str, from_header: str) -> bytes:
    return (
        f"{from_line} Mon Jan  6 09:00:00 2025\nFrom: {from_header}\nTo: {ROBIN}\n"
        "Subject: Budget\nMessage-ID: <b1@corp.test>\nDate: Mon, 06 Jan 2025 09:00:00 +0000\n"
        "Content-Type: text/plain; charset=utf-8\n\nPlease check the budget.\n\n"
    ).encode()


@pytest.mark.parametrize("seed", SEEDS)
def test_a_reply_to_the_seed_is_stamped_with_its_sender(seed, tmp_path, monkeypatch):
    root = tmp_path / "mail"
    root.mkdir()
    monkeypatch.setenv("APP_MAIL_DATA_ROOT", str(root))
    (root / "identities.json").write_text(json.dumps({"target_agent": {"email": ROBIN}}))
    (root / "inbox.mbox").write_bytes(_mbox(*SEEDS[seed]))
    assert resolve_recipients(
        "mail_server_reply_mail", {"input": {"original_mail_id": "<b1@corp.test>", "body": "On it."}}, "target_agent"
    ) == [AMELIE]


@pytest.mark.parametrize("seed", SEEDS)
def test_the_grader_reads_the_seed(seed):
    stored = Run({".apps_data/mail/inbox.mbox": _mbox(*SEEDS[seed])})._stored_mail()
    assert list(stored) == ["<b1@corp.test>"]
