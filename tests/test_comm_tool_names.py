"""The mail and chat write tools are named once, in the world contract, and everyone reads that list."""

from __future__ import annotations

import ast
from pathlib import Path

from coworker_bench.compiler import coordinator as compiler_coordinator
from coworker_bench.environment.apps._shared.world_contract.world_contract import envelope
from coworker_bench.environment.coordinator import deliveries, mail_recipients
from coworker_bench.grader import run as grader_run
from coworker_bench.task import tool_catalog, tool_vocabulary

MAIL_WRITES = {
    "mail_server_send_mail",
    "mail_server_reply_mail",
    "mail_server_reply_all_mail",
    "mail_server_forward_mail",
}
CHAT_POSTS = {"chat_server_post_message", "chat_server_reply_to_thread"}


def test_the_lists_hold_the_tools_they_held_before():
    assert set(envelope.MAIL_WRITE_TOOLS) == MAIL_WRITES
    assert envelope.MAIL_DELIVERY_TOOLS == MAIL_WRITES
    assert set(envelope.CHAT_POST_TOOLS) == CHAT_POSTS
    assert envelope.COMM_WRITE_TOOLS == MAIL_WRITES | CHAT_POSTS
    assert len(envelope.MAIL_WRITE_TOOLS) == len(MAIL_WRITES)
    assert len(envelope.CHAT_POST_TOOLS) == len(CHAT_POSTS)


def test_every_name_is_a_tool_an_app_serves():
    assert tool_catalog.served_tools() >= envelope.COMM_WRITE_TOOLS


def test_the_write_pattern_matches_exactly_these_tools():
    pattern = tool_vocabulary.COMM_WRITE_RE
    for tool in MAIL_WRITES | CHAT_POSTS:
        assert pattern.fullmatch(tool), tool
    for tool in (
        "mail_server_read_mail",
        "mail_server_list_mails",
        "chat_server_get_channel_history",
        "chat_server_add_reaction",
        "chat_server_send_message",
    ):
        assert not pattern.search(tool), tool


def test_other_modules_use_the_same_objects():
    assert deliveries.CHAT_POST_TOOLS is envelope.CHAT_POST_TOOLS
    assert deliveries.MAIL_DELIVERY_TOOLS is envelope.MAIL_DELIVERY_TOOLS
    assert mail_recipients.MAIL_DELIVERY_TOOLS is envelope.MAIL_DELIVERY_TOOLS
    assert grader_run.MAIL_DELIVERY_TOOLS is envelope.MAIL_DELIVERY_TOOLS
    assert compiler_coordinator.COMM_WRITE_TOOLS is envelope.COMM_WRITE_TOOLS
    assert compiler_coordinator.CHAT_POST_TOOLS is envelope.CHAT_POST_TOOLS
    assert compiler_coordinator.MAIL_WRITE_TOOLS is envelope.MAIL_WRITE_TOOLS


SRC = Path(__file__).resolve().parents[1] / "src" / "coworker_bench"


def test_no_module_types_its_own_list_of_these_tools():
    """A set, tuple or list naming both chat post tools, or three of the mail write tools, is a second copy of
    the list. (A pair such as one app's reply tools is a different, smaller list.)
    """
    copies = []
    for path in sorted(SRC.rglob("*.py")):
        if ".venv" in path.parts or path.name == "envelope.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
                names = {e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
                if names >= set(envelope.CHAT_POST_TOOLS) or len(names & envelope.MAIL_DELIVERY_TOOLS) >= 3:
                    copies.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert copies == []
