"""Did a tool call take effect? One rule, read by the world and by the grader.

Every app answers with the result envelope (`Envelope`) as structured content: `ok`, `data` when the call took effect, and `error` (`code`, `message`, `field`) when it did not. `outcome` reads it: whether the call took effect, why not, the id a write created or changed, and whether code that ran failed (`code_exec` exiting non-zero or timing out counts as an act for triggers and the grade, but fails a scripted world event).

A call recorded with no envelope (an archived run whose apps answered with text) is read by the text rules `refusal` and `failure`, so such a run grades the same. Stdlib only.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal, NotRequired, TypedDict, get_args

# The mail and chat tools that write; tests/test_comm_tool_names.py pins them to what the apps serve.
# The mail tools store a mail whose id is the envelope's `data.id`; a forward to X counts as mailing X.
# The order is the one the compiler writes into watched tool lists.
MAIL_WRITE_TOOLS = (
    "mail_server_send_mail",
    "mail_server_reply_mail",
    "mail_server_reply_all_mail",
    "mail_server_forward_mail",
)
# The chat tools that post a message: what a scripted line with no `action` compiles to.
CHAT_POST_TOOLS = ("chat_server_post_message", "chat_server_reply_to_thread")
MAIL_DELIVERY_TOOLS = frozenset(MAIL_WRITE_TOOLS)
COMM_WRITE_TOOLS = frozenset(MAIL_WRITE_TOOLS) | frozenset(CHAT_POST_TOOLS)
# The text rules for a call recorded with no envelope (see the module docstring).
MAIL_ID_RE = re.compile(r"Mail ID:\s*(<[^>]+>)")
# A mail tool answered with a status, never with file content, so this opening is always a refusal.
_MAIL_FAILURES = (
    "error:",
    "error reading original mail",
    "mailbox is currently busy",
    "mail not found with id",
    "no attachment named",
    "no attachments on mail",
)
# The tool wrapper's own failures, never written by app content, so they hold on any tool.
_WRAPPER_FAILURES = ("internal error:", "error executing tool", "output validation error:", "invalid params:")

CODE_EXEC_TOOL = "code_execution_server_code_exec"
# The apps that write their own answers as JSON, so an `error` or `success` key is the app speaking.
# Other apps return content someone else wrote (a file read, a sheet read, what code printed), so a JSON file
# whose top level says `"error": "card declined"` is a file, not a refusal.
_JSON_APPS = ("calendar_server_", "chat_server_")
# Tools whose answer is content, never a status: the wrapper's failure text in one is the content.
# (In the world a wrapper failure is an error result, which is recorded as failed without this rule.)
_CONTENT_APPS = ("filesystem_server_",)
# A sheets READ answers with the file's own content, so it is refused only on the exact forms the app writes for a
# path or tab it cannot serve or a file it failed to open; a cell that says "Invalid entry" is content. The forms are
# every string the read tools return, and tests/test_call_took_effect.py re-reads the app to keep it so. Where the app
# appends `repr(exc)`, the form requires one (`SomeError(...)`).
_OFFICE_TOOLS = ("sheets_server_",)
_OFFICE_READ = re.compile(r"sheets_server_(read|get|list|search|filter)_")
_EXC = r"[A-Za-z_][\w.]*\(.*\)"
_OFFICE_READ_REFUSAL = re.compile(
    r"File path is required|File path must start with /|File path must end with \.(xlsx|csv)"
    r"|(Invalid path|File not found|Not a file): /.*"
    r"|Tab index \d+ is out of range\. Available sheets: \d+"
    r"|Tab index must be a non-negative integer|Row limit must be a non-negative integer"
    r"|(Delimiter|Encoding) must be a non-empty string|Filters must be a list"
    r"|At least one filter condition is required"
    r"|Cell range must be a range like 'A1:D100', not a single cell"
    r"|The workbook's tabs changed since you last read it, .*"
    r"|Filter error: Column '.*' (is out of range\. Available columns: |not found\. ).*"
    r"|(Failed to (access file|read file|load workbook|load workbook for formulas|parse CSV)"
    r"|Invalid filter conditions|Invalid cell (range|reference) '.*'"
    r"|Unexpected error|Unexpected error reading CSV): "
    + _EXC
    + r"|Failed to decode file with encoding '.*': "
    + _EXC
    + r"\. Try a different encoding \(e\.g\., 'latin-1', 'cp1252', 'utf-8-sig'\)\."
)
# The one read refusal that spans lines: pydantic's repr of filter conditions it could not parse.
_FILTER_CONDITIONS_REFUSAL = re.compile(
    r"Invalid filter conditions: \d+ validation errors? for list\[FilterCondition\]\n.*", re.DOTALL
)
# A WRITE answers with the app's own status, never with content: "Status: success" or "'status':
# 'success'". So a one-line write answer opening like one of the app's refusal messages is a refusal.
_OFFICE_WRITE_REFUSAL = re.compile(
    r"(file path |file name |directory |file not found|not a file|invalid |failed to |unknown "
    r"|unsupported |unexpected error|path traversal|permission denied"
    r"|image file not found|file already exists|at least one "
    r"|operations must"
    r"|cell reference is|cell must|tab index |tab name |sheet name is|sheets must"
    r"|row limit must|table |row \d|tab '|sheet '"
    r"|named range '|cell [a-z]+\d+ already contains|[a-z_]+ is required"
    r"|[a-z_]+ must be |the workbook's tabs changed"
    r"|could not |cannot |duplicate sheet name |chart type must "
    r"|image path must |data range must "
    r"|(categories_column|data range '[^']*'|row \d+ in sheet '[^']*') (must|has only) )",
    re.IGNORECASE,
)


def _office_refusal(tool_name: str, text: str) -> bool:
    if tool_name == "sheets_server_filter_tab" and _FILTER_CONDITIONS_REFUSAL.fullmatch(text):
        return True
    if not tool_name.startswith(_OFFICE_TOOLS) or "\n" in text:
        return False
    if _OFFICE_READ.match(tool_name):
        return _OFFICE_READ_REFUSAL.fullmatch(text) is not None
    return _OFFICE_WRITE_REFUSAL.match(text) is not None


def _json_object(text: str) -> dict | None:
    try:
        answer = json.loads(text)
    except ValueError:
        return None
    return answer if isinstance(answer, dict) else None


def _json_refusal(tool_name: str, answer: dict) -> str | None:
    """Why a JSON answer from a `_JSON_APPS` app says the call did not happen, or None."""
    if answer.get("error"):
        return str(answer["error"])
    if answer.get("success") is False:
        return str(answer.get("message") or "the app answered success: false")
    for value in answer.values():
        if isinstance(value, dict) and (value.get("success") is False or value.get("error")):
            return str(value.get("error") or value.get("message") or "the app answered success: false")
    return None


def refusal(tool_name: str, result_text: str | None) -> str | None:
    """Why the app refused a call it answered WITHOUT an error result, or None if it took effect.

    `result_text` is the answer's text: whole in the world, the recorded summary in the grader. A
    call with no answer text (None) is not judged here."""
    if result_text is None:
        return None
    tool_name = tool_name or ""
    text = result_text.strip()
    low = text.lower()
    if low.startswith(_WRAPPER_FAILURES) and not tool_name.startswith(_CONTENT_APPS):
        return text
    if tool_name in MAIL_DELIVERY_TOOLS and MAIL_ID_RE.search(text) is None:
        return text or "the mail app stored no mail"
    if tool_name.startswith("mail_server_") and low.startswith(_MAIL_FAILURES):
        return text
    if _office_refusal(tool_name, text):
        return text
    if tool_name.startswith(_JSON_APPS) and (answer := _json_object(text)) is not None:
        return _json_refusal(tool_name, answer)
    return None


def failure(tool_name: str, result_text: str | None) -> str | None:
    """`refusal`, or why a call that ran did not succeed: `code_exec` answering `success: false`.

    For a scripted world action only. The agent's or a coworker's failed code still counts as an
    act (see the module docstring)."""
    if (reason := refusal(tool_name, result_text)) is not None:
        return reason
    if tool_name == CODE_EXEC_TOOL and (answer := _json_object((result_text or "").strip())):
        if answer.get("success") is False:
            return str(answer.get("output") or answer.get("error") or "the code failed")
    return None


ErrorCode = Literal[
    "invalid_input",  # a value is empty, blank, malformed, over its cap, or a patch names nothing
    "not_found",  # no such item, or one the caller may not see (same text either way)
    "forbidden",  # the caller can see the item but may not do this (delete someone else's post)
    "conflict",  # the item changed since the caller's `expected_version`, or a position moved
    "too_large",  # an input over its size cap
    "wrong_state",  # the item exists but is not in a state that allows this
    "no_caller",  # the call carries no caller stamp, or one that names no person
    "unavailable",  # a dependency is down (LibreOffice, the store is locked past its timeout)
    "internal",  # a bug; the message never carries a traceback or a physical path
]
ERROR_CODES = frozenset(get_args(ErrorCode))


class Error(TypedDict):
    code: ErrorCode
    message: str  # one sentence for the agent
    field: NotRequired[str]  # the argument it is about, dotted ("request.channel_id")


class Envelope(TypedDict):
    ok: bool
    data: dict | None  # the tool's own answer; None when ok is false
    error: Error | None  # None when ok is true


# A write's `data` always carries:
#   "id": str        the opaque id of the item it created or changed
#   "changed": bool  False when the write was a no-op (already deleted, same values)
#   "version": int   the item's version after the write (store-backed apps)


@dataclass(frozen=True)
class Outcome:
    ok: bool  # the call took effect
    code: str | None  # the envelope's `error.code`; None for a call read by the text rules
    message: str | None  # why it did not take effect, or why code that ran failed
    id: str | None  # `data.id`: the item a write created or changed
    changed: bool | None  # `data.changed`: False when a write was a no-op
    act_failed: bool  # the call took effect but did not succeed: code exited non-zero or timed out


def envelope_of(structured: object) -> Envelope | None:
    """`structured` when it is a well-formed envelope, else None."""
    if not isinstance(structured, dict) or not {"ok", "data", "error"} <= structured.keys():
        return None
    ok, data, error = structured["ok"], structured["data"], structured["error"]
    if not isinstance(ok, bool):
        return None
    if ok:
        return structured if isinstance(data, dict) and error is None else None
    if data is not None or not isinstance(error, dict):
        return None
    if error.get("code") not in ERROR_CODES or not isinstance(error.get("message"), str):
        return None
    return structured


def outcome(tool_name: str, structured: dict | None, text: str | None) -> Outcome:
    """ok / code / id / changed for any recorded call. Reads the envelope when there is one.

    `structured` is the call's structured content, `text` its answer text. Only `structured` is read
    as an envelope: an envelope-shaped answer TEXT may be content someone else wrote (a file read).
    With no envelope, the text rules above decide: `ok` is `refusal(...) is None`, and `act_failed`
    is `failure`'s extra case (code that ran and failed)."""
    if (envelope := envelope_of(structured)) is not None:
        if not envelope["ok"]:
            error = envelope["error"]
            return Outcome(
                ok=False, code=error["code"], message=error["message"], id=None, changed=None, act_failed=False
            )
        data = envelope["data"]
        item_id, changed = data.get("id"), data.get("changed")
        message = None
        if tool_name == CODE_EXEC_TOOL:
            # A killed command ran, so it took effect, but it did not finish: it failed.
            exit_code = data.get("exit_code")
            if data.get("timed_out") is True:
                message = "the code timed out"
            elif isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0:
                message = f"the code exited {exit_code}"
        act_failed = message is not None
        return Outcome(
            ok=True,
            code=None,
            message=message,
            id=item_id if isinstance(item_id, str) else None,
            changed=changed if isinstance(changed, bool) else None,
            act_failed=act_failed,
        )
    if (reason := refusal(tool_name, text)) is not None:
        return Outcome(ok=False, code=None, message=reason, id=None, changed=None, act_failed=False)
    reason = failure(tool_name, text)
    return Outcome(ok=True, code=None, message=reason, id=None, changed=None, act_failed=reason is not None)
