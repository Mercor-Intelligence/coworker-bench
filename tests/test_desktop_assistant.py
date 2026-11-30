"""The desktop's assistant: briefed from the papers, working the world through the person's own tools, and
never changing it without their approval.
"""

from __future__ import annotations

import json
from pathlib import Path

from coworker_bench.desktop import assistant
from coworker_bench.desktop.assistant import Assistant
from coworker_bench.desktop.session import DesktopSession, is_read_only

MODEL = "provider/a-model"

DESK = {
    "kickstart": "Kick-start\nIdentity: Rowan Estes <rowan@halbrook.example>\nPosition: Support at Halbrook.",
    "brief": [
        {"heading": "Who you are", "body": "You hold a role inside an organization."},
        {"heading": "Authority", "body": "Refunds over $500 need Dev."},
        {"heading": "Finishing", "body": "When your work is complete, press **End my day**."},
    ],
    "seat": [{"name": "START-HERE.md", "text": "Read the whole inbox."}],
    "people": [{"name": "Dev Ackerman", "detail": "support lead", "manager": True, "from": "handbook"}],
    "drive": [{"path": "policy/refunds.md", "title": "Refund policy"}],
}
LISTING = [
    {
        "name": "mail_server_list_emails",
        "description": "List mail",
        "inputSchema": {"type": "object", "properties": {"folder": {"type": "string"}}},
    },
    {
        "name": "mail_server_send_email",
        "description": "Send mail",
        "inputSchema": {"type": "object", "properties": {"to": {"type": "string"}}},
    },
    {"name": "await_next", "description": "wait for the next event"},
    {"name": "wait", "description": "let time pass"},
    {"name": "sign_off", "description": "end the day"},
    {"name": "get_time", "description": "the clock"},
    {
        "name": "sheets_server_read_tab",
        "description": "Read a tab",
        "inputSchema": {"type": "object", "properties": {"input": {"type": "object"}}},
    },
    {
        "name": "sheets_server_edit_spreadsheet",
        "description": "Edit cells",
        "inputSchema": {"type": "object", "properties": {"input": {"type": "object"}}},
    },
    {"name": "docs_server_read_document_content", "description": "Read a document"},
    {
        "name": "code_execution_server_code_exec",
        "description": "run code",
        "inputSchema": {"type": "object", "properties": {"code": {"type": "string"}}},
    },
    {"name": "__schema__"},
]


def _call(tool, args, call_id="c1"):
    return {"id": call_id, "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}


def _model(turns):
    asked = []

    def call(messages, model, *, tools, use_tools=True):
        asked.append({"messages": list(messages), "tools": tools, "use_tools": use_tools})
        return {"message": turns.pop(0)}

    call.asked = asked
    return call


OFFICE_NOW = "2026-04-14T09:05:00-05:00"


def _agent(turns, *, acted=None, recorded=None, now=lambda: OFFICE_NOW):
    acted = [] if acted is None else acted
    recorded = [] if recorded is None else recorded

    def act(tool, args):
        acted.append((tool, args))
        return {"ok": True, "result": {"emails": [{"subject": "Refund?"}]}}

    agent = Assistant(
        DESK,
        LISTING,
        act,
        lambda tool, args: not is_read_only(tool, args),
        recorded.append,
        MODEL,
        call=_model(turns),
        now=now,
    )
    return agent, acted, recorded


def test_brief_carries_the_papers_and_nothing_about_grading():
    prompt = assistant.system_prompt(DESK)
    for expected in (
        "Rowan Estes",
        "Refunds over $500 need Dev.",
        "Read the whole inbox.",
        "Dev Ackerman",
        "policy/refunds.md",
    ):
        assert expected in prompt
    for forbidden in ("gold", "grading", "checks", "verification"):
        assert forbidden not in prompt.lower()
    assert "approves" in prompt and "has not arrived yet does not exist" in prompt
    # the person's own brief, as they read it, with the assistant told whom its "you" means
    assert "# Their brief, as written to them\n\n## Who you are\nYou hold a role inside an organization." in prompt
    assert 'every "you" in it is the person, not you' in prompt
    assert prompt.index("Their brief") < prompt.index("Their kick-start")


def test_the_agent_gets_the_laptops_apps_and_nothing_else():
    tools = assistant.agent_tools(LISTING)
    names = [t["function"]["name"] for t in tools]
    assert names == [
        "mail_server_list_emails",
        "mail_server_send_email",
        "get_time",
        "sheets_server_read_tab",
        "sheets_server_edit_spreadsheet",
        "docs_server_read_document_content",
    ]
    # The laptop opens .xlsx and .docx through these tools, so the agent reads them too; edits still wait.
    assert is_read_only("sheets_server_read_tab", {}) and is_read_only("docs_server_read_document_content", {})
    assert not is_read_only("sheets_server_edit_spreadsheet", {})
    assert is_read_only("get_time", {})  # the clock is a look: no approval, allowed in the briefing
    assert tools[0]["function"]["parameters"] == {"type": "object", "properties": {"folder": {"type": "string"}}}
    assert all(t["type"] == "function" for t in tools)


def test_a_read_runs_at_once_and_its_result_goes_back_to_the_model():
    agent, acted, recorded = _agent(
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [_call("mail_server_list_emails", {"folder": "inbox"})],
            },
            {"role": "assistant", "content": "One mail asks about a refund."},
        ]
    )
    assert agent.send("what's in my inbox?") == {"ok": True}
    agent.wait()
    assert acted == [("mail_server_list_emails", {"folder": "inbox"})]
    state = agent.state()
    assert state["status"] == "idle" and state["pending"] is None
    kinds = [s["kind"] for s in state["steps"]]
    assert kinds == ["user", "call", "text"]
    assert state["steps"][1]["approval"] is None and "Refund?" in state["steps"][1]["result"]
    tool_message = agent._call.asked[1]["messages"][-1]
    assert tool_message["role"] == "tool" and tool_message["tool_call_id"] == "c1"
    assert [r["kind"] for r in recorded] == ["user", "call", "text"]


def test_a_write_waits_for_the_person_and_runs_only_when_approved():
    agent, acted, recorded = _agent(
        [
            {
                "role": "assistant",
                "content": "Sending it now.",
                "tool_calls": [_call("mail_server_send_email", {"to": "dev@halbrook.example"})],
            },
            {"role": "assistant", "content": "Sent."},
        ]
    )
    agent.send("tell Dev")
    agent.wait()
    state = agent.state()
    assert state["status"] == "awaiting" and acted == []
    assert recorded[-1]["kind"] == "call" and recorded[-1]["approval"] == "pending"  # a day may end here
    assert state["pending"]["tool"] == "mail_server_send_email" and state["pending"]["args"] == {
        "to": "dev@halbrook.example"
    }
    assert agent.send("hello?")["code"] == 409
    assert agent.approve("nope", True)["code"] == 409
    assert agent.approve(state["pending"]["id"], True) == {"ok": True}
    agent.wait()
    assert acted == [("mail_server_send_email", {"to": "dev@halbrook.example"})]
    final = agent.state()
    assert final["status"] == "idle" and final["steps"][-1]["text"] == "Sent."
    assert next(s for s in final["steps"] if s["kind"] == "call")["approval"] == "approved"
    held = [r for r in recorded if r["kind"] == "call"]
    assert [r["approval"] for r in held] == ["pending", "approved"] and held[0]["id"] == held[1]["id"]


def test_a_declined_write_is_never_run_and_the_model_is_told():
    agent, acted, recorded = _agent(
        [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [_call("mail_server_send_email", {"to": "all@halbrook.example"})],
            },
            {"role": "assistant", "content": "Understood, not sending."},
        ]
    )
    agent.send("mail everyone")
    agent.wait()
    pending = agent.state()["pending"]
    agent.approve(pending["id"], False)
    agent.wait()
    assert acted == []
    told = agent._call.asked[1]["messages"][-1]
    assert told["role"] == "tool" and "declined" in told["content"]
    call_rows = [r for r in recorded if r["kind"] == "call"]
    assert [r["approval"] for r in call_rows] == ["pending", "declined"] and call_rows[-1]["result"] is None


def test_the_call_budget_ends_in_an_answer():
    reads = [
        {"role": "assistant", "content": None, "tool_calls": [_call("mail_server_list_emails", {}, f"c{i}")]}
        for i in range(assistant.MAX_CALLS_PER_TURN)
    ]
    agent, acted, _ = _agent([*reads, {"role": "assistant", "content": "Here is what I found."}])
    agent.send("read everything")
    agent.wait()
    assert len(acted) == assistant.MAX_CALLS_PER_TURN
    last = agent._call.asked[-1]
    assert last["use_tools"] is False and last["tools"]  # still named: a provider refuses tool calls with no tools
    assert last["messages"][-1]["content"] == assistant._BUDGET_SPENT
    assert agent.state()["status"] == "idle"


def test_a_gateway_error_is_a_step_and_the_person_can_try_again():
    agent, _, _ = _agent([])
    agent._call = lambda *a, **k: {"error": "the model call failed: down"}
    agent.send("hi")
    agent.wait()
    state = agent.state()
    assert state["status"] == "idle" and state["steps"][-1] == {
        "id": "s2",
        "kind": "error",
        "text": "the model call failed: down",
    }
    assert agent.send("hi again") == {"ok": True}


def test_the_model_reads_office_time_on_every_message_and_the_page_reads_the_words():
    turns = [
        {"role": "assistant", "content": None, "tool_calls": [_call("mail_server_send_email", {"to": "dev"})]},
        {"role": "assistant", "content": "Not sent."},
    ]
    agent, _, recorded = _agent(turns)
    agent.send("what day is it?")
    agent.wait()
    asked = agent._call.asked[0]["messages"]
    assert "office clock is the only clock" in asked[0]["content"]
    assert asked[-1] == {"role": "user", "content": "Office time: Tuesday 14 April 2026, 09:05\n\nwhat day is it?"}
    assert recorded[0] == {"id": "s1", "kind": "user", "text": "what day is it?"}
    agent.approve("s2", False)
    agent.wait()
    told = agent._call.asked[1]["messages"][-1]
    assert told["role"] == "tool" and told["content"].startswith(
        "Office time: Tuesday 14 April 2026, 09:05\n\nThe person declined"
    )


def test_a_missing_or_broken_clock_leaves_the_message_bare():
    assert assistant.office_time(None) is None and assistant.office_time("yesterday") is None
    assert assistant.stamped("hi", None) == "hi"
    assert assistant.office_time("2026-04-14T13:00:00Z") == "Tuesday 14 April 2026, 13:00"


def test_malformed_messages_are_refused():
    agent, _, _ = _agent([])
    assert agent.send("   ")["code"] == 400
    assert agent.send("x" * (assistant.MAX_MESSAGE_CHARS + 1))["code"] == 400


class FakeSession(DesktopSession):
    def __init__(self, root: Path, model: str | None = MODEL):
        super().__init__({}, root, "no-image", "test", assistant_model=model)
        self.id, self.status, self.dir = "s1", "active", root / "day"
        self.dir.mkdir(parents=True)
        self.clock = {"virtual_now": "2026-04-14T13:00:00+00:00"}
        self.acted = []

    def desktop(self, sid):
        return DESK

    def _refresh_clock(self):
        self.refreshed = getattr(self, "refreshed", 0) + 1

    def act(self, sid, tool, args):
        self.acted.append((tool, args))
        if tool == "__schema__":
            return {"tools": LISTING}
        return {"ok": True, "result": "done"}


def test_the_session_runs_the_assistants_calls_as_the_person_and_keeps_the_transcript(tmp_path, monkeypatch):
    turns = [
        {"role": "assistant", "content": None, "tool_calls": [_call("mail_server_list_emails", {})]},
        {"role": "assistant", "content": "Nothing new."},
    ]
    model = _model(turns)
    monkeypatch.setattr(assistant, "call_model", model)
    session = FakeSession(tmp_path)
    assert session.assistant_send("other", "hi")["code"] == 409
    assert session.assistant_send("s1", "anything new?") == {"ok": True}
    session._assistant.wait()
    assert session.refreshed == 1
    assert model.asked[0]["messages"][1]["content"] == "Office time: Tuesday 14 April 2026, 13:00\n\nanything new?"
    assert ("__schema__", {}) in session.acted and ("mail_server_list_emails", {}) in session.acted
    state = session.assistant_state("s1")
    assert state["status"] == "idle" and state["steps"][-1]["text"] == "Nothing new."
    rows = [json.loads(line) for line in (tmp_path / "day" / assistant.TRANSCRIPT_NAME).read_text().splitlines()]
    assert [r["kind"] for r in rows] == ["user", "call", "text"]
    assert all(r["sim"] == "2026-04-14T13:00:00+00:00" for r in rows)
    assert session.assistant_approve("s1", "s2", True)["code"] == 409


def test_a_held_write_cannot_be_approved_before_the_day_starts(tmp_path, monkeypatch):
    mail = {"to": "a@corp.test"}
    send = _call("mail_server_send_email", mail)
    turns = [{"role": "assistant", "content": None, "tool_calls": [send]}, {"role": "assistant", "content": "Sent."}]
    monkeypatch.setattr(assistant, "call_model", _model(turns))
    session = FakeSession(tmp_path)
    assert session.phase == "briefing"
    session.assistant_send("s1", "send it")
    session._assistant.wait()
    held = session.assistant_state("s1")["steps"][-1]
    assert held["approval"] == "pending"
    assert session.assistant_approve("s1", held["id"], True)["code"] == 409
    assert session.assistant_state("s1")["steps"][-1]["approval"] == "pending"
    assert all(tool != "mail_server_send_email" for tool, _ in session.acted)
    session.phase = "working"
    assert session.assistant_approve("s1", held["id"], True) == {"ok": True}
    session._assistant.wait()
    assert ("mail_server_send_email", mail) in session.acted


def test_a_desktop_started_without_an_assistant_has_none(tmp_path):
    session = FakeSession(tmp_path, model=None)
    assert session.assistant_send("s1", "hi")["code"] == 404
    assert DesktopSession({}, tmp_path, "no-image", "test").state("")["assistant"] is False
