"""After the agent's day ends, the world lets it read and nothing else."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("fastmcp")

from fastmcp import Client, FastMCP

from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.agents.models import (
    TARGET_AGENT_ACTOR_ID_VALUE,
)
from coworker_bench.environment.coordinator.config.models import (
    ClockConfig,
    CoordinatorConfig,
)
from coworker_bench.environment.coordinator.day_end import only_reads
from coworker_bench.environment.coordinator.deliveries import VERB_DISPATCH_KEY
from coworker_bench.environment.coordinator.events.models import (
    EventDefinition,
    ToolCallCountEventTrigger,
    ToolCallSelector,
)
from coworker_bench.environment.coordinator.middleware import (
    CoordinatorToolCallMiddleware,
)
from coworker_bench.grader.health import selector_matches

START = "2027-01-05T08:00:00+00:00"
END = "2027-01-05T17:00:00+00:00"
# Fires on the agent's first mail listing; no actions, so the occurrence record is all it leaves.
ON_A_READ = EventDefinition(
    event_id="on_a_read",
    trigger=ToolCallCountEventTrigger(
        count=1, selector=ToolCallSelector(actor_id=TARGET_AGENT_ACTOR_ID_VALUE, tool_name="mail_server_list_mails")
    ),
)


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A started coordinator on a virtual clock, in front of a fake mail app that counts what it serves."""
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    coordinator.store.config.write(
        CoordinatorConfig(
            enabled=True, events=[ON_A_READ], clock=ClockConfig(mode="virtual", start_time=START, end_time=END)
        )
    )
    coordinator.store.clock.configure("virtual", START, END)
    coordinator._started = True  # start() would also check the gateway, which this test has none of
    runtime.set_coordinator_for_tests(coordinator)

    served: list[str] = []
    app = FastMCP("world")

    @app.tool(name="mail_server_send_mail")
    def send_mail(to: str, caller_actor_id: str | None = None) -> dict:  # a world action names its actor
        served.append(f"send:{to}")
        return {"ok": True}

    @app.tool(name="mail_server_list_mails")
    def list_mails(caller_actor_id: str | None = None) -> dict:
        served.append("list")
        return {"mails": []}

    app.add_middleware(CoordinatorToolCallMiddleware())
    yield app, coordinator, served
    runtime.set_coordinator_for_tests(None)


def call(app, name, args=None, meta=None):
    async def go():
        async with Client(app) as client:
            return await client.call_tool(name, args or {}, raise_on_error=False, meta=meta)

    return asyncio.run(go())


def ledger(coordinator):
    return [(c.tool_name, c.error) for c in coordinator.store.observations.tool_calls.read()]


def test_a_mail_sent_after_sign_off_is_refused(world):
    """A mail sent after sign-off must be refused, not sent and recorded with no error where it
    could be graded."""
    app, coordinator, served = world
    assert not call(app, "sign_off").is_error
    result = call(app, "mail_server_send_mail", {"to": "jose"})
    assert result.is_error
    assert "signed off" in result.content[0].text
    assert served == []
    assert ledger(coordinator)[-1][0] == "mail_server_send_mail"
    assert ledger(coordinator)[-1][1].startswith("rejected (day over)")


def test_a_scripted_world_event_acting_as_the_agent_still_runs_after_the_day(world):
    """An event action that names the agent, such as one settling at the end of the day, must still
    run. It must not be refused like the agent's own write."""
    app, coordinator, served = world
    coordinator.store.clock.advance(9 * 3600)
    result = call(app, "mail_server_send_mail", {"to": "jose"}, meta={VERB_DISPATCH_KEY: True})
    assert not result.is_error
    assert served == ["send:jose"]


def test_reading_still_works_after_sign_off(world):
    """Reads were served before and still are."""
    app, _, served = world
    call(app, "sign_off")
    assert not call(app, "mail_server_list_mails").is_error
    assert served == ["list"]


def test_a_mail_sent_at_the_end_of_the_day_is_refused(world):
    """With the clock at the horizon, an app call must be refused."""
    app, coordinator, served = world
    coordinator.store.clock.advance(9 * 3600)
    result = call(app, "mail_server_send_mail", {"to": "jose"})
    assert result.is_error
    assert "work day is over" in result.content[0].text
    assert served == []


def test_a_wait_that_reaches_the_end_of_the_day_says_so(world):
    """`wait` at the horizon must answer with a status that tells the agent the day ended."""
    app, _, _ = world
    out = json.loads(call(app, "wait", {"seconds": 10 * 3600}).content[0].text)
    assert out["status"] == "day_complete"
    out = json.loads(call(app, "wait", {"seconds": 60}).content[0].text)
    assert out["status"] == "day_complete"


def test_a_wait_inside_the_day_has_no_status(world):
    """Unchanged: a wait that ends before the horizon reports no status."""
    app, _, _ = world
    out = json.loads(call(app, "wait", {"seconds": 60}).content[0].text)
    assert "status" not in out


def test_a_read_inside_the_day_fires_its_event(world):
    """Unchanged: the event below is live, so the next test's silence means something."""
    app, coordinator, _ = world
    call(app, "mail_server_list_mails")
    assert coordinator.store.event_occurrences.event_ids() == {"on_a_read"}


def test_a_read_after_sign_off_fires_no_event(world):
    """A read after sign-off must not be recorded like any other call. The checkpoint that runs
    before the final snapshot must not count it, fire the event or put the coworker's move in the
    snapshot."""
    app, coordinator, _ = world
    call(app, "sign_off")
    assert not call(app, "mail_server_list_mails").is_error
    asyncio.run(coordinator.finish_actions())
    assert coordinator.store.event_occurrences.event_ids() == set()


def test_the_grader_does_not_count_a_read_after_sign_off_either(world):
    """The grader replays triggers on the ledger to report events that should have fired. Counting the
    stamped read would report this event as missing, a fault the world did not have."""
    app, coordinator, _ = world
    call(app, "sign_off")
    call(app, "mail_server_list_mails")
    read = json.loads(coordinator.store.observations.tool_calls.calls_path.read_text().splitlines()[-1])
    assert read["day_over"] is True
    selector = ON_A_READ.trigger.selector.model_dump(mode="json")
    assert not selector_matches(read, selector)
    assert selector_matches({**read, "day_over": False}, selector)


@pytest.mark.parametrize(
    "name, args, reads",
    [
        ("mail_server_read_mail", {}, True),
        ("mail_server_send_mail", {}, False),
        ("mail_server_save_attachment", {}, False),
        ("code_execution_server_code_exec", {}, False),
        ("sheets_server_read_tab", {}, True),
        ("sheets_server_edit_spreadsheet", {}, False),
        ("read_tab", {}, True),
        ("calendar_server_calendar", {"request": {"action": "list"}}, True),
        ("calendar_server_calendar", {"request": {"action": "create"}}, False),
        ("calendar_server_calendar", {}, False),
        ("no_such_tool", {}, False),
    ],
)
def test_which_calls_only_read(name, args, reads):
    assert only_reads(name, args) is reads
