"""What the gateway records for the agent's own refused and failed calls."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("fastmcp")

from fastmcp import Client, FastMCP

from coworker_bench.environment.coordinator.config.models import CoordinatorConfig
from coworker_bench.environment.coordinator.middleware import CoordinatorToolCallMiddleware
from coworker_bench.environment.coordinator.runtime import Coordinator, set_coordinator_for_tests

CAL_GONE = '{"action":"delete","error":null,"delete":{"success":false,"error":"Event not found with ID: evt_review"}}'
SHEET_GONE = "File not found: /reports/q3.xlsx"
CODE_FAILED = '{"success":false,"output":"Exit code: 1"}'


@pytest.fixture
def world(tmp_path):
    coordinator = Coordinator(root=tmp_path / "coordinator")
    coordinator.store.config.write(CoordinatorConfig(enabled=True))
    coordinator._started = True
    set_coordinator_for_tests(coordinator)
    yield coordinator
    set_coordinator_for_tests(None)


def _call(tool: str, answer: str) -> None:
    app = FastMCP("world")

    def answer_tool(request: dict, caller_actor_id: str | None = None) -> str:
        return answer

    app.tool(answer_tool, name=tool)
    app.add_middleware(CoordinatorToolCallMiddleware())

    async def call() -> None:
        async with Client(app) as client:
            await client.call_tool(tool, {"request": {}})

    asyncio.run(call())


@pytest.mark.parametrize(
    "tool,answer,reason",
    [
        ("calendar_server_calendar", CAL_GONE, "Event not found with ID: evt_review"),
        ("sheets_server_edit_spreadsheet", SHEET_GONE, SHEET_GONE),
    ],
)
def test_the_agents_refused_call_is_recorded_as_an_error(world, tool, answer, reason):
    """The agent's refused call must be recorded with an error, so it does not count for `does:
    tool` triggers."""
    _call(tool, answer)
    [call] = world.store.observations.tool_calls.read()
    assert call.error == reason


def test_the_agents_failed_code_is_recorded_as_an_act(world):
    """Unchanged: code that ran and failed is a step the agent took."""
    _call("code_execution_server_code_exec", CODE_FAILED)
    [call] = world.store.observations.tool_calls.read()
    assert call.error is None


def test_a_long_mail_answer_keeps_its_mail_id_for_the_grade(world):
    """The record must not cut an answer to its first 500 characters. A send that bounced for many
    addresses puts `Mail ID:` past that point, and the grade, reading the record, must count the
    mail as sent, as the world does."""
    from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import refusal

    undelivered = ", ".join(f"nobody{i}@corp.test" for i in range(40))
    answer = (
        f"Mail sent successfully! NOT delivered to {undelivered}: no such address. A bounce from "
        "mailer-daemon is in your inbox. Mail ID: <m1@corp.test>, Recipients: 1 (ana@corp.test)"
    )
    assert len(answer) > 500
    _call("mail_server_send_mail", answer)
    [call] = world.store.observations.tool_calls.read()
    assert call.error is None
    assert refusal("mail_server_send_mail", call.result_summary["text"]) is None
