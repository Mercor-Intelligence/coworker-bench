"""`outcome()` reads a call's envelope when it has one, and the text rules when it does not."""

from __future__ import annotations

import json

import pytest
from test_call_took_effect import CODE_FAILED, CODE_OK, REFUSED, TOOK_EFFECT

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import (
    ERROR_CODES,
    Outcome,
    failure,
    outcome,
    refusal,
)

CODE = "code_execution_server_code_exec"


@pytest.mark.parametrize("tool,text", REFUSED + TOOK_EFFECT)
def test_without_an_envelope_outcome_is_the_text_rule(tool, text):
    result = outcome(tool, None, text)
    assert result.ok == (refusal(tool, text) is None)
    assert result.act_failed == (result.ok and failure(tool, text) is not None)
    assert result.code is None


@pytest.mark.parametrize("tool,text", REFUSED)
def test_a_text_refusal_carries_its_reason(tool, text):
    assert outcome(tool, None, text).message == refusal(tool, text)


def test_failed_code_took_effect_but_failed():
    result = outcome(CODE, None, CODE_FAILED)
    assert result.ok is True
    assert result.act_failed is True
    assert result.message == failure(CODE, CODE_FAILED)


def test_code_that_ran_cleanly_took_effect():
    assert outcome(CODE, None, CODE_OK) == Outcome(
        ok=True, code=None, message=None, id=None, changed=None, act_failed=False
    )


def test_no_answer_text_is_not_judged():
    assert outcome("mail_server_send_mail", None, None).ok is True


def test_a_refusing_envelope_wins_over_a_mail_id_in_the_text():
    structured = {
        "ok": False,
        "data": None,
        "error": {"code": "invalid_input", "message": "Subject cannot be empty", "field": "subject"},
    }
    result = outcome("mail_server_send_mail", structured, "Mail ID: <m1@example.com>")
    assert result == Outcome(
        ok=False, code="invalid_input", message="Subject cannot be empty", id=None, changed=None, act_failed=False
    )


def test_an_accepting_envelope_wins_over_refusal_text():
    structured = {"ok": True, "data": {"id": "evt_9", "changed": False, "version": 3}, "error": None}
    result = outcome("calendar_server_calendar", structured, '{"error": "Event not found"}')
    assert result == Outcome(ok=True, code=None, message=None, id="evt_9", changed=False, act_failed=False)


def test_an_envelope_reports_code_that_exited_non_zero():
    ran = {
        "ok": True,
        "data": {"exit_code": 1, "output": "Traceback", "timed_out": False, "truncated": False},
        "error": None,
    }
    assert outcome(CODE, ran, "").act_failed is True
    ran["data"]["exit_code"] = 0
    assert outcome(CODE, ran, "").act_failed is False


def test_an_envelope_reports_code_that_timed_out():
    killed = {
        "ok": True,
        "data": {"exit_code": None, "output": "Command execution timed out", "timed_out": True, "truncated": False},
        "error": None,
    }
    result = outcome(CODE, killed, "")
    assert result.ok is True
    assert result.act_failed is True
    assert result.message == "the code timed out"
    text = json.dumps({"success": False, "output": "Command execution timed out"})
    assert outcome(CODE, None, text).act_failed is True


def test_an_envelope_shaped_file_read_is_content():
    content = json.dumps({"ok": False, "data": None, "error": {"code": "not_found", "message": "card declined"}})
    assert outcome("filesystem_server_read_text_file", None, content).ok is True
    wrapped = {"result": content}  # how FastMCP wraps a plain string answer
    assert outcome("filesystem_server_read_text_file", wrapped, content).ok is True


@pytest.mark.parametrize(
    "structured",
    [
        {"ok": "false", "data": None, "error": {"code": "not_found", "message": "x"}},
        {"ok": False, "data": None, "error": {"code": "card_declined", "message": "x"}},
        {"ok": False, "data": None, "error": None},
        {"ok": False, "data": {"id": "x"}, "error": {"code": "not_found", "message": "x"}},
        {"ok": True, "data": None, "error": None},
        {"ok": True, "data": {}, "error": {"code": "not_found", "message": "x"}},
        {"ok": False, "error": {"code": "not_found", "message": "x"}},
        ["ok", False],
    ],
)
def test_a_malformed_envelope_falls_back_to_the_text(structured):
    tool, text = "mail_server_send_mail", "Mail ID: <m1@example.com>"
    assert outcome(tool, structured, text).ok is True


def test_the_error_codes_are_the_documented_nine():
    assert {
        "invalid_input",
        "not_found",
        "forbidden",
        "conflict",
        "too_large",
        "wrong_state",
        "no_caller",
        "unavailable",
        "internal",
    } == ERROR_CODES
