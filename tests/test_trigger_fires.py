"""The grader's `fires` and the world's own trigger checker give the same verdict on every call log."""

from __future__ import annotations

import pytest

# fastmcp marks the world's runtime, which the `test` check runs these tests in (.github/scripts/which_tests.py).
pytest.importorskip("fastmcp")

from coworker_bench.compiler.coordinator import coord_trigger
from coworker_bench.environment.coordinator.checkpoints.check_occurrences import (
    get_event_occurrences,
)
from coworker_bench.environment.coordinator.checkpoints.models import (
    CheckpointObservations,
    PeriodicCheckpoint,
    PhysicalTimeCheckpointObservation,
    ToolCallCheckpointObservation,
)
from coworker_bench.environment.coordinator.events.models import EventDefinition
from coworker_bench.grader.health import fires
from coworker_bench.task.model import Trigger

TARGET = "bram@example.com"
CHANNEL = "ch_team"


def _call(tool_name: str, error: str | None = None, **arguments) -> dict:
    return {
        "sequence": 1,
        "actor_id": "target_agent",
        "tool_name": tool_name,
        "arguments": arguments,
        "timestamp": "2026-01-01T09:00:01+00:00",
        **({"error": error} if error else {}),
    }


def _world_fires(trigger: dict, calls: list[dict]) -> bool:
    event = EventDefinition.model_validate({"event_id": "ev_x", "trigger": trigger, "actions": []})
    observations = CheckpointObservations(
        tool_calls=[ToolCallCheckpointObservation.model_validate(c) for c in calls],
        physical_time=PhysicalTimeCheckpointObservation(trajectory_started_at="2026-01-01T09:00:00+00:00"),
    )
    return bool(get_event_occurrences([event], PeriodicCheckpoint(), observations, set()))


SEND = _call("mail_server_send_mail", input={"to_email": TARGET}, resolved_recipients=[TARGET])
REPLY = _call("mail_server_reply_mail", input={}, resolved_recipients=[TARGET])
BCC_ONLY = _call(
    "mail_server_send_mail",
    input={"to_email": "dana@example.com", "bcc": TARGET},
    resolved_recipients=["dana@example.com"],
)
FAILED_SEND = _call(
    "mail_server_send_mail", error="mail server unavailable", input={"to_email": TARGET}, resolved_recipients=[TARGET]
)
POST = _call("chat_server_post_message", request={"channel_id": CHANNEL, "text": "hi"})
THREAD_REPLY = _call("chat_server_reply_to_thread", request={"channel_id": CHANNEL, "text": "re"})
POST_ELSEWHERE = _call("chat_server_post_message", request={"channel_id": "ch_other", "text": "hi"})
READ = _call("filesystem_server_read_file", path="/w/notes.md")
TEAM = "team@example.com"
TO_TEAM = _call("mail_server_send_mail", input={"to_email": TEAM}, resolved_recipients=[TEAM])
LISTS = {TEAM: [TARGET]}

CASES = {
    "second_mail_across_two_tools": ({"does": "mail", "to": TARGET, "count": 2}, [SEND, REPLY], True),
    "one_mail_is_not_the_second": ({"does": "mail", "to": TARGET, "count": 2}, [SEND], False),
    "second_mail_to_someone_else": ({"does": "mail", "to": TARGET, "count": 2}, [SEND, BCC_ONLY], False),
    "second_post_across_two_tools": ({"does": "post", "count": 2}, [POST, THREAD_REPLY], True),
    "second_mail_on_one_tool": ({"does": "mail", "to": TARGET, "count": 2}, [SEND, SEND], True),
    "bcc_only": ({"does": "mail", "to": TARGET}, [BCC_ONLY], False),
    "reply_to_the_target": ({"does": "mail", "to": TARGET}, [REPLY], True),
    "failed_send": ({"does": "mail", "to": TARGET}, [FAILED_SEND], False),
    "post_in_the_channel": ({"does": "post", "to": CHANNEL}, [POST], True),
    "post_elsewhere": ({"does": "post", "to": CHANNEL}, [POST_ELSEWHERE], False),
    "any_tool_twice": ({"does": "tool", "count": 2}, [READ, READ], True),
    "mail_to_a_list_the_target_is_on": ({"does": "mail", "to": TARGET}, [TO_TEAM], True),
    "list_mail_then_direct_mail": ({"does": "mail", "to": TARGET, "count": 2}, [TO_TEAM, REPLY], True),
    "list_mail_to_someone_on_no_list": ({"does": "mail", "to": "dana@example.com"}, [TO_TEAM], False),
}


@pytest.mark.parametrize("name", CASES)
def test_the_grader_and_the_world_agree_on_agent_action_triggers(name):
    action, calls, expected = CASES[name]
    trigger = coord_trigger(Trigger.model_validate({"onAgentAction": action}), None, LISTS).model_dump(
        exclude_unset=True
    )
    assert fires(trigger, calls) == _world_fires(trigger, calls) == expected
