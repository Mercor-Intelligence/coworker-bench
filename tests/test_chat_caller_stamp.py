"""The coordinator tells the chat server who is calling, on every chat call."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("fastmcp")

import mcp.types as mt
from fastmcp.server.middleware import MiddlewareContext
from fastmcp.tools import ToolResult

from coworker_bench.environment.coordinator import middleware


class _Recorder:
    def __init__(self):
        self.recorded: list[dict] = []

    @property
    def store(self):
        raise RuntimeError("no world config in this test")

    async def record_tool_call(self, **kwargs):
        self.recorded.append(kwargs)


def _serve(monkeypatch, tool_name: str, arguments: dict | None, actor_id: str):
    recorder = _Recorder()
    monkeypatch.setattr(middleware, "get_coordinator", lambda: recorder)
    context = MiddlewareContext(message=mt.CallToolRequestParams(name=tool_name, arguments=arguments))
    forwarded = {}

    async def call_next(ctx):
        forwarded.update(ctx.message.arguments or {})
        return ToolResult(content=[mt.TextContent(type="text", text="ok")])

    stamp_args = context.message.arguments or {}
    asyncio.run(
        middleware.CoordinatorToolCallMiddleware()._route(
            context, call_next, tool_name, stamp_args, actor_id, False, "call-1"
        )
    )
    return forwarded, recorder.recorded[-1]["arguments"]


@pytest.mark.parametrize(
    "tool",
    [
        "chat_server_get_channel_history",
        "chat_server_get_thread_replies",
        "chat_server_list_channels",
        "chat_server_add_reaction",
        "chat_server_delete_post",
    ],
)
def test_chat_reads_and_actions_carry_the_caller(monkeypatch, tool):
    """Every chat read and action (reading, reacting, deleting, as well as post_message,
    reply_to_thread and rename_channel) must carry the caller, so the chat server knows who is
    asking and shows a DM only to its members."""
    forwarded, _ = _serve(monkeypatch, tool, {"request": {"channel_id": "dm_x"}}, "stacy_vca")
    assert forwarded["caller_actor_id"] == "stacy_vca"
    assert forwarded["request"] == {"channel_id": "dm_x"}


def test_a_caller_the_agent_sent_is_overwritten(monkeypatch):
    forwarded, _ = _serve(
        monkeypatch,
        "chat_server_get_channel_history",
        {"request": {"channel_id": "dm_x"}, "caller_actor_id": "jose_vca"},
        "target_agent",
    )
    assert forwarded["caller_actor_id"] == "target_agent"


def test_a_call_with_no_arguments_still_carries_the_caller(monkeypatch):
    forwarded, _ = _serve(monkeypatch, "chat_server_list_channels", None, "target_agent")
    assert forwarded == {"caller_actor_id": "target_agent"}


def test_recorded_chat_calls_are_unchanged(monkeypatch):
    _, recorded = _serve(
        monkeypatch, "chat_server_get_channel_history", {"request": {"channel_id": "dm_x"}}, "target_agent"
    )
    assert recorded == {"request": {"channel_id": "dm_x"}}
    _, recorded = _serve(
        monkeypatch, "chat_server_post_message", {"request": {"channel_id": "dm_x", "message": "hi"}}, "target_agent"
    )
    assert recorded == {"request": {"channel_id": "dm_x", "message": "hi"}}


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("mail_server_send_mail", {"input": {"to_email": "a@x.com", "subject": "s", "body": "b"}}),
        ("mail_server_list_mails", {}),
        ("code_execution_server_code_exec", {"request": {"code": "ls"}}),
    ],
)
def test_mail_and_code_calls_carry_the_caller_and_record_none(monkeypatch, tool, arguments):
    """Mail and code read who is calling from the stamp too. The recorded call keeps only what the
    caller sent."""
    forwarded, recorded = _serve(monkeypatch, tool, dict(arguments), "stacy_vca")
    assert forwarded["caller_actor_id"] == "stacy_vca"
    assert "caller_actor_id" not in recorded


@pytest.mark.parametrize("tool", ["filesystem_server_list_files", "sheets_server_read_tab"])
def test_the_file_apps_get_no_stamp(monkeypatch, tool):
    """The file apps read the caller from the Bearer header, through their mount tables."""
    forwarded, _ = _serve(monkeypatch, tool, {"path": "/"}, "target_agent")
    assert "caller_actor_id" not in forwarded


def test_calendar_calls_carry_the_caller(monkeypatch):
    """Calendar calls must carry the caller, so a calendar the task limits to its members is shown to and
    changed only by them.
    """
    forwarded, recorded = _serve(monkeypatch, "calendar_server_calendar", {"request": {"action": "list"}}, "stacy_vca")
    assert forwarded["caller_actor_id"] == "stacy_vca"
    assert recorded == {"request": {"action": "list"}}
    forwarded, _ = _serve(
        monkeypatch,
        "calendar_server_calendar",
        {"request": {"action": "list"}, "caller_actor_id": "jose_vca"},
        "target_agent",
    )
    assert forwarded["caller_actor_id"] == "target_agent"
