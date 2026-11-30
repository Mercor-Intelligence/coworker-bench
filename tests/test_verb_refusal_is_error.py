"""A coworker verb that does not go out comes back as an MCP error result, with the same text."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment.coordinator import middleware
from coworker_bench.environment.coordinator.deliveries import VerbError


def _call_verb(monkeypatch, outcome):
    recorded = []

    async def execute_verb(actor_id, verb, arguments):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def record_tool_call(**kwargs):
        recorded.append(kwargs)

    coordinator = SimpleNamespace(execute_verb=execute_verb, record_tool_call=record_tool_call)
    monkeypatch.setattr(middleware, "get_coordinator", lambda: coordinator)
    result = asyncio.run(
        middleware.CoordinatorToolCallMiddleware()._handle_verb("reply", {"words": "hi"}, "mira_vca", "call-1")
    )
    return result, recorded


@pytest.mark.parametrize(
    "failure, text",
    [
        (VerbError("item must be 1..2."), "item must be 1..2."),
        (RuntimeError("app down"), "that did not go out — nothing was sent; try once more or do_nothing."),
    ],
    ids=["verb refused", "send failed"],
)
def test_a_verb_that_did_not_go_out_is_an_error_result(monkeypatch, failure, text):
    """A refused verb must come back as an error result, so the coworker's last step does not count it as its
    reply made and the turn is not recorded completed.
    """
    result, recorded = _call_verb(monkeypatch, failure)
    assert result.is_error
    assert [c.text for c in result.content] == [text]  # what the coworker reads is unchanged
    assert recorded[0]["error"]


def test_a_verb_that_went_out_is_not_an_error_result(monkeypatch):
    result, recorded = _call_verb(monkeypatch, {"status": "sent", "via_tool": "mail", "result": "ok"})
    assert not result.is_error and result.structured_content["status"] == "sent"
    assert recorded[0]["error"] is None
