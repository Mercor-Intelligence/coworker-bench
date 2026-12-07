"""A scripted event whose tool call the app refused is recorded as failed, not completed."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("fastmcp")

from fastmcp import FastMCP

from coworker_bench.environment.coordinator.checkpoints.models import (
    EventOccurrence,
    PhysicalTimeElapsedEventTriggerOccurrence,
)
from coworker_bench.environment.coordinator.events.models import (
    CallMCPToolAction,
    EventDefinition,
    PhysicalTimeElapsedEventTrigger,
)
from coworker_bench.environment.coordinator.runtime import Coordinator

NOT_FOUND = "Error: Original mail not found with ID: <nope@corp.test>"
BUSY = "Mailbox is currently busy. Please try again in a moment."
SENT = "Mail sent successfully! Mail ID: <r1@corp.test>, Recipients: 1 (me@corp.test)"


def _coordinator(tmp_path, answer: str) -> Coordinator:
    """A coordinator whose mail app answers every reply with `answer`."""
    app = FastMCP("mail")

    @app.tool
    def mail_server_reply_mail(input: dict) -> str:
        return answer

    coordinator = Coordinator(root=tmp_path / "coordinator")
    coordinator._mcp_proxy = app
    return coordinator


def _event(delay_seconds: float = 0) -> EventDefinition:
    action = CallMCPToolAction(
        action_id="reply",
        actor_id="mira_vca",
        tool_name="mail_server_reply_mail",
        arguments={"input": {"original_mail_id": "<nope@corp.test>", "body": "x"}},
        delay_seconds=delay_seconds,
    )
    return EventDefinition(
        event_id="mira_replies", trigger=PhysicalTimeElapsedEventTrigger(after_seconds=0), actions=[action]
    )


def _fire(coordinator: Coordinator, event: EventDefinition) -> EventOccurrence:
    """Record the event as occurring now and run its actions, as a checkpoint would."""
    coordinator.store.event_occurrences.create(
        EventOccurrence(
            event=event,
            status="running",
            occurred_at="2025-01-06T09:00:00+00:00",
            checkpoint="periodic",
            trigger=PhysicalTimeElapsedEventTriggerOccurrence(
                trajectory_started_at="2025-01-06T09:00:00+00:00", elapsed_seconds=0
            ),
        )
    )
    asyncio.run(coordinator._run_event_actions(coordinator.store.event_occurrences.read(event.event_id)))
    return coordinator.store.event_occurrences.read(event.event_id)


@pytest.mark.parametrize("answer", [NOT_FOUND, BUSY])
def test_a_refused_action_fails_the_event(tmp_path, answer):
    """A refused action must fail the event. The dispatch and the event must not be recorded
    `completed` just because the call did not raise."""
    occurrence = _fire(_coordinator(tmp_path, answer), _event())
    [dispatch] = occurrence.dispatches
    assert dispatch.status == "failed"
    assert answer in dispatch.error
    assert occurrence.status == "failed"


@pytest.mark.parametrize("answer", [NOT_FOUND, BUSY])
def test_a_refused_delayed_action_fails_when_it_comes_due(tmp_path, answer):
    """A refused delayed action must fail when it comes due. The delayed reply must not be rewritten
    from `scheduled` to `completed`."""
    coordinator = _coordinator(tmp_path, answer)
    _fire(coordinator, _event(delay_seconds=60))
    [completion] = coordinator.store.completions.read().pending
    asyncio.run(coordinator._dispatch_completion(completion))
    [dispatch] = coordinator.store.event_occurrences.read("mira_replies").dispatches
    assert dispatch.status == "failed"
    assert answer in dispatch.error


def test_a_sent_reply_completes_the_event(tmp_path):
    """Unchanged: a reply the app stored completes the event."""
    occurrence = _fire(_coordinator(tmp_path, SENT), _event())
    [dispatch] = occurrence.dispatches
    assert dispatch.status == "completed"
    assert occurrence.status == "completed"


# Every other app, and every actor, under the same rule (envelope.refusal): a calendar update of
# an event that is gone, a spreadsheet edit of a missing file, and scripted code that ran and failed. Answers copied from real calls to the apps.
CAL_GONE = (
    '{"action":"update","error":null,"help":null,"create":null,"read":null,"update":'
    '{"success":false,"event_id":null,"message":"Event not found",'
    '"error":"Event not found with ID: evt_review"},"delete":null,"list":null}'
)
SHEET_GONE = "File not found: /reports/q3.xlsx"
CODE_FAILED = '{"success":false,"output":"Traceback ...\\nExit code: 1"}'


@pytest.mark.parametrize(
    "tool,actor,answer,reason",
    [
        ("calendar_server_calendar", "coordinator", CAL_GONE, "Event not found with ID: evt_review"),
        ("calendar_server_calendar", "bob_vca", CAL_GONE, "Event not found with ID: evt_review"),
        ("sheets_server_edit_spreadsheet", "coordinator", SHEET_GONE, SHEET_GONE),
        ("code_execution_server_code_exec", "coordinator", CODE_FAILED, "Exit code: 1"),
    ],
)
def test_a_scripted_action_any_app_refused_fails_the_event(tmp_path, tool, actor, answer, reason):
    """A scripted action that any app refuses must fail its event, so run health does not count the
    situation as arisen."""
    app = FastMCP("world")

    def answer_tool(request: dict) -> str:
        return answer

    app.tool(answer_tool, name=tool)
    coordinator = Coordinator(root=tmp_path / "coordinator")
    coordinator._mcp_proxy = app
    action = CallMCPToolAction(action_id="a", actor_id=actor, tool_name=tool, arguments={"request": {}})
    event = EventDefinition(
        event_id="scripted",
        trigger=PhysicalTimeElapsedEventTrigger(after_seconds=0),
        actions=[action],
        attributed_to=None if actor == "coordinator" else actor,
    )
    occurrence = _fire(coordinator, event)
    [dispatch] = occurrence.dispatches
    assert dispatch.status == "failed"
    assert reason in dispatch.error
    assert occurrence.status == "failed"
