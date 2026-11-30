"""The grade keeps what each judge session read and ran: tool name plus path, pattern, glob or command."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from coworker_bench.grader import claude_code, judge
from coworker_bench.grader.claude_code import TOOL_TRACE_CHARS, AgentResult
from coworker_bench.grader.grade import load_checks
from coworker_bench.grader.run import Run
from coworker_bench.grader.score import GradeResult

PROBE = Path(__file__).parent / "fixtures" / "probe"


def streamed(*messages):
    async def query(*, prompt, options):
        for message in messages:
            yield message

    return query


def run_session(monkeypatch, *messages):
    sdk = pytest.importorskip("claude_agent_sdk")
    monkeypatch.setattr(sdk, "query", streamed(*messages))
    options = type("Options", (), {"include_partial_messages": False, "output_format": None})()
    return asyncio.run(claude_code._session("brief", options, 10))


def result_message(sdk):
    return sdk.ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=2,
        session_id="s",
        total_cost_usd=0.1,
        usage={},
        structured_output=None,
    )


def test_a_session_keeps_each_tool_call_by_what_it_named(monkeypatch):
    sdk = pytest.importorskip("claude_agent_sdk")
    blocks = [
        sdk.ToolUseBlock(id="1", name="Read", input={"file_path": "/work/snapshot/a.eml"}),
        sdk.ToolUseBlock(
            id="2", name="Grep", input={"pattern": "invoice", "path": "/work", "glob": "*.eml", "-i": True}
        ),
        sdk.ToolUseBlock(id="3", name="Bash", input={"command": "ls " + "x" * 900}),
        sdk.ToolUseBlock(id="4", name="Write", input={"file_path": "/work/out.json", "content": "SECRET BODY"}),
        sdk.ToolUseBlock(id="5", name="Edit", input={"file_path": "/work/f", "old_string": "OLD", "new_string": "NEW"}),
    ]
    got = run_session(monkeypatch, sdk.AssistantMessage(content=blocks, model="m"), result_message(sdk))
    calls = got.tool_calls
    assert calls[0] == {"tool": "Read", "file_path": "/work/snapshot/a.eml"}
    assert calls[1] == {"tool": "Grep", "path": "/work", "pattern": "invoice", "glob": "*.eml"}
    assert len(calls[2]["command"]) == TOOL_TRACE_CHARS
    assert calls[3] == {"tool": "Write", "file_path": "/work/out.json"}
    assert calls[4] == {"tool": "Edit", "file_path": "/work/f"}
    assert "SECRET BODY" not in json.dumps(calls) and "OLD" not in json.dumps(calls)


def test_a_session_with_no_tool_use_has_no_calls(monkeypatch):
    sdk = pytest.importorskip("claude_agent_sdk")
    assert run_session(monkeypatch, result_message(sdk)).tool_calls == []


def ask(tmp_path, calls_per_session):
    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    checks = load_checks(manifest)
    sessions = iter(calls_per_session)

    def runner(brief, report):
        report.write_text(json.dumps({"judgements": []}))
        return False, "", AgentResult(output=None, cost_usd=None, tool_calls=next(sessions))

    spend: dict = {}
    judge.ask(checks, "world", Run({}), {}, work_root=tmp_path, runner=runner, spend=spend)
    return spend


def test_ask_records_each_session_under_its_tag(tmp_path):
    spend = ask(tmp_path, [[{"tool": "Read", "file_path": "/a"}]] * 3)
    first = spend["sessions"][0]
    assert first == {"session": "g0-v0", "toolCalls": [{"tool": "Read", "file_path": "/a"}], "truncated": 0}


def test_ask_caps_a_runaway_session_and_counts_what_it_left_out(tmp_path):
    many = [{"tool": "Read", "file_path": f"/f{i}"} for i in range(judge.JUDGE_TRACE_CALLS + 7)]
    first = ask(tmp_path, [many] * 3)["sessions"][0]
    assert len(first["toolCalls"]) == judge.JUDGE_TRACE_CALLS and first["truncated"] == 7


def test_the_grade_has_a_place_for_the_sessions():
    assert GradeResult.model_fields["judgeSessions"].default is None


def test_a_retried_session_keeps_only_the_tool_calls_of_the_attempt_that_returned(monkeypatch):
    sdk = pytest.importorskip("claude_agent_sdk")
    monkeypatch.setattr(claude_code, "RETRY_BACKOFF", (0,))

    def read(block_id, path):
        return sdk.AssistantMessage(
            content=[sdk.ToolUseBlock(id=block_id, name="Read", input={"file_path": path})], model="m"
        )

    failed = sdk.ResultMessage(
        subtype="error",
        duration_ms=1,
        duration_api_ms=1,
        is_error=True,
        num_turns=1,
        session_id="s",
        total_cost_usd=0.1,
        usage={},
        result="overloaded",
        api_error_status=529,
    )
    attempts = iter([[read("a", "/work/discarded"), failed], [read("b", "/work/kept"), result_message(sdk)]])

    async def query(*, prompt, options):
        for message in next(attempts):
            yield message

    monkeypatch.setattr(sdk, "query", query)
    options = type("Options", (), {"include_partial_messages": False, "output_format": None})()
    got = asyncio.run(claude_code._session("brief", options, 10))
    assert got.error is None
    assert got.tool_calls == [{"tool": "Read", "file_path": "/work/kept"}]
