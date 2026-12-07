"""One rule for "did this call take effect", read by the world and by the grader."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from coworker_bench.environment.apps._shared.world_contract.world_contract.envelope import failure, refusal
from coworker_bench.grader.run import Run, _refused
from coworker_bench.task.run_bundle import CALLS_PATH

CODE_FAILED = json.dumps({"success": False, "output": "Traceback ...\nExit code: 1"})
CODE_OK = json.dumps({"success": True, "output": "hello\n"})

REFUSED = [
    # calendar: the refusal is one level down, under the action's name
    (
        "calendar_server_calendar",
        '{"action":"update","error":null,"help":null,"create":null,'
        '"read":null,"update":{"success":false,"event_id":null,'
        '"message":"Event not found","error":"Event not found with ID: '
        'evt_review"},"delete":null,"list":null}',
    ),
    # spreadsheets: one line of text
    ("sheets_server_edit_spreadsheet", "File not found: /reports/q3.xlsx"),
    (
        "sheets_server_add_content_text",
        "Cell C3 already contains a value: 'y'. Cannot overwrite existing cell. Use edit_spreadsheet to modify.",
    ),
    ("sheets_server_create_chart", "Sheet 'Nope' does not exist"),
    ("sheets_server_delete_tab", "Tab index 99 is out of range. Available sheets: 6"),
    ("sheets_server_create_chart", "Data range must be a valid range like 'A1:C10'"),
    # a read refuses only in the app's exact words for a path or tab it cannot serve
    ("sheets_server_read_tab", "File not found: /reports/q3.xlsx"),
    ("sheets_server_read_tab", "Tab index 4 is out of range. Available sheets: 2"),
    # ... or a file it failed to open or parse
    ("sheets_server_read_tab", "Failed to access file: PermissionError(13, 'Permission denied')"),
    ("sheets_server_read_tab", "Failed to read file: OSError('disk')"),
    ("sheets_server_read_tab", "Failed to load workbook: InvalidFileException('not a workbook')"),
    ("sheets_server_read_tab", "Failed to load workbook for formulas: KeyError('xl/workbook.xml')"),
    ("sheets_server_read_tab", "Invalid cell range 'A1:ZZZ': ValueError('Invalid column index 18278')"),
    ("sheets_server_read_tab", "Invalid cell reference 'A0': ValueError('Row numbers must be >= 1')"),
    ("sheets_server_read_tab", "Unexpected error: TypeError('NoneType')"),
    ("sheets_server_list_tabs_in_spreadsheet", "Failed to load workbook: BadZipFile('File is not a zip file')"),
    ("sheets_server_filter_tab", "Invalid cell range 'B2:': ValueError('bad range')"),
    (
        "sheets_server_filter_tab",
        "Filter error: Column 'Region' not found. Available headers: 'Name', 'Qty'. Or use column letters: A, B",
    ),
    ("sheets_server_filter_tab", "Filter error: Column 'Z' is out of range. Available columns: A, B"),
    (
        "sheets_server_filter_tab",
        "Invalid filter conditions: 1 validation error for list[FilterCondition]\n"
        "0.operator\n  Field required [type=missing, input_value={'column': 'A'}, "
        "input_type=dict]",
    ),
    (
        "sheets_server_read_csv",
        "Failed to decode file with encoding 'utf-8': UnicodeDecodeError('utf-8', "
        "b'\\xff', 0, 1, 'invalid start byte'). Try a different encoding (e.g., "
        "'latin-1', 'cp1252', 'utf-8-sig').",
    ),
    ("sheets_server_read_csv", "Failed to parse CSV: Error('field larger than field limit (131072)')"),
    ("sheets_server_read_csv", "Unexpected error reading CSV: MemoryError()"),
    (
        "sheets_server_filter_tab",
        "The workbook's tabs changed since you last read it, so tab indexes may "
        "now point at different tabs. Call list_tabs_in_spreadsheet again and "
        "use the new indexes.",
    ),
    # mail: a send that names no stored mail, and a read the app refused
    ("mail_server_send_mail", "Error: subject: Subject cannot be empty"),
    ("mail_server_read_mail", "Error: Mail not found with ID: <x@corp.test>"),
    # the tool wrapper
    ("sheets_server_read_tab", "Internal error: Error calling tool 'read_tab'"),
]

TOOK_EFFECT = [
    (
        "calendar_server_calendar",
        json.dumps({"action": "update", "error": None, "update": {"success": True, "event_id": "evt_review"}}),
    ),
    ("sheets_server_edit_spreadsheet", "{'status': 'success', 'file_path': '/a.xlsx', 'operations_applied': 1}"),
    ("sheets_server_list_tabs_in_spreadsheet", "{'worksheets': [{'name': 'Sheet', 'index': 0}]}"),
    ("sheets_server_read_tab", "Range: all\nTable:\n\tA\n1\tFile not found"),
    ("mail_server_send_mail", "Mail sent successfully! Mail ID: <m1@corp.test>, Recipients: 1"),
    # a file whose text opens like a refusal is still a file the app read
    ("filesystem_server_read_text_file", "File not found: this line is the file's own text"),
    # a JSON file is a file, whatever its keys say; so is what code printed
    ("filesystem_server_read_text_file", '{"ticket":"T-12","error":"card declined"}'),
    ("filesystem_server_read_text_file", '{"build":"api","result":{"success":false,"error":"timeout"}}'),
    ("filesystem_server_read_text_file", "Internal error: the text of a log file"),
    ("code_execution_server_code_exec", json.dumps({"success": True, "output": '{"error": "x"}'})),
    ("sheets_server_read_csv", "{'rows': [{'error': 'card declined', 'success': False}]}"),
    # a compact read of one cell or one row is one line of whatever the file holds
    ("sheets_server_read_tab", "File not found"),
    ("sheets_server_read_tab", "Invalid entry, see notes"),
    ("sheets_server_read_tab", "Table 3 is reserved"),
    ("sheets_server_read_csv", "Row 1,Failed to ship,2026-11-02"),
    ("sheets_server_filter_tab", "Sheet 'Q3' does not exist yet"),
    # the app's opening words with no `repr(exc)` after them are content too
    ("sheets_server_read_tab", "Unexpected error: customer was double billed"),
    ("sheets_server_read_csv", "Failed to parse CSV: see ticket T-12"),
    ("sheets_server_filter_tab", "Filter error: none"),
    ("sheets_server_filter_tab", "Invalid filter conditions: 2 rows\nRow 3"),
    ("code_execution_server_code_exec", CODE_OK),
    # code that ran and failed is an act, not a refusal
    ("code_execution_server_code_exec", CODE_FAILED),
]


def _rec(tool: str, text: str) -> dict:
    return {"tool_name": tool, "result_summary": {"text": text}, "error": None}


@pytest.mark.parametrize("tool,text", REFUSED)
def test_world_and_grader_both_see_a_refusal(tool, text):
    assert refusal(tool, text) is not None
    assert _refused(_rec(tool, text))


@pytest.mark.parametrize("tool,text", TOOK_EFFECT)
def test_world_and_grader_both_see_a_call_that_took_effect(tool, text):
    assert refusal(tool, text) is None
    assert not _refused(_rec(tool, text))


def test_the_spreadsheet_write_rules_hold_only_the_spreadsheets_app_words():
    """The text rules read a spreadsheet answer from an archived run. Refusals that only an app this repo does
    not have wrote (Word documents and slides) are not among them.
    """
    for text in (
        "Heading text must not be empty",
        "Comments not supported. Requires python-docx 1.2.0 or later.",
        "Flip direction is required for flip operation",
        "Bullet list 'items' must be a list",
        "Image insertion only supports paragraph or run targets, got: table",
        "The document changed since you last read it: elements were added or removed.",
    ):
        assert refusal("sheets_server_edit_spreadsheet", text) is None, text
    assert refusal("sheets_server_create_chart", "Data range 'A1:A3' has only 1 column(s).") is not None


def test_failed_code_is_an_act_but_a_failed_scripted_action():
    """A failed `code_exec` still counts as an act, in the world's triggers (the gateway records no `error` for
    it) and in the grade. A scripted world action whose code failed did not do what the task wrote, so its
    event fails (`failure`).
    """
    assert refusal("code_execution_server_code_exec", CODE_FAILED) is None
    assert failure("code_execution_server_code_exec", CODE_FAILED) is not None
    assert failure("code_execution_server_code_exec", CODE_OK) is None
    assert failure("calendar_server_calendar", dict(REFUSED)["calendar_server_calendar"]) is not None


def test_the_grade_keeps_failed_code_and_drops_a_refused_calendar_update():
    """`Run.calls()` must keep the failed `code_exec` that the world's triggers counted, and drop the calendar
    update the app refused.
    """
    records = [
        {"sequence": 1, "actor_id": "target_agent", **_rec("code_execution_server_code_exec", CODE_FAILED)},
        {
            "sequence": 2,
            "actor_id": "target_agent",
            **_rec("calendar_server_calendar", dict(REFUSED)["calendar_server_calendar"]),
        },
        {
            "sequence": 3,
            "actor_id": "target_agent",
            **_rec("sheets_server_edit_spreadsheet", dict(REFUSED)["sheets_server_edit_spreadsheet"]),
        },
    ]
    run = Run({CALLS_PATH: "\n".join(json.dumps(r) for r in records).encode()})
    assert [c["sequence"] for c in run.calls()] == [1]


# Every read tool of the spreadsheets app whose refusals are answered text.
_APPS = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "environment" / "apps"
_OFFICE_READ_TOOLS = {
    "sheets_server_": ("spreadsheets", ["filter_tab", "list_tabs_in_spreadsheet", "read_csv", "read_tab"]),
}


def _sample(node: ast.expr) -> str:
    if isinstance(node, ast.Constant):
        return node.value
    out = []
    for part in node.values:
        if isinstance(part, ast.Constant):
            out.append(part.value)
            continue
        expr = ast.unparse(part.value)
        spec = ast.unparse(part.format_spec) if part.format_spec else ""
        if expr.startswith("repr(") or part.conversion == ord("r"):
            out.append("ValueError('boom')")
        elif expr == "file_path":
            out.append("/data/q3.x")
        elif expr == "extension":
            out.append(".xlsx")
        elif ".1f" in spec:
            out.append("61.3")
        else:
            out.append("3")
    return "".join(out)


def _is_text(node: ast.expr) -> bool:
    return isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, str))


def _refusal_texts(tree: ast.Module):
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id == "Refusal" and len(node.args) > 1 and _is_text(node.args[1]):
            yield node.lineno, _sample(node.args[1])
        elif node.func.id == "failed" and node.args and _is_text(node.args[0]):
            yield node.lineno, f"{_sample(node.args[0])}: ValueError('boom')"


def _returned_strings():
    for prefix, (app, tools) in _OFFICE_READ_TOOLS.items():
        shared = _APPS / app / "utils" / "refusals.py"
        if shared.is_file():
            # `failed` and `refusing_failures` refuse an unexpected failure as `internal` or
            # `unavailable`; their text is read only from the envelope, never by these text rules.
            helpers = ast.parse(shared.read_text())
            helpers.body = [
                n
                for n in helpers.body
                if not (isinstance(n, ast.FunctionDef) and n.name in ("failed", "refusing_failures"))
            ]
            for line, text in _refusal_texts(helpers):
                yield f"{prefix}{tools[0]}", line, text
        for tool in tools:
            tree = ast.parse((_APPS / app / "tools" / f"{tool}.py").read_text())
            func = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == tool)
            for node in ast.walk(func):
                if isinstance(node, ast.Return) and _is_text(node.value):
                    yield f"{prefix}{tool}", node.lineno, _sample(node.value)
            for line, text in _refusal_texts(tree):
                yield f"{prefix}{tool}", line, text


_READ_REFUSALS = list(_returned_strings())


def test_the_enumerated_read_tools_are_every_office_read_tool():
    on_disk = {
        f"{prefix}{path.stem}"
        for prefix, (app, _) in _OFFICE_READ_TOOLS.items()
        for path in (_APPS / app / "tools").glob("*.py")
        if re.match(r"(read|get|list|search|filter)_", path.stem)
    }
    listed = {f"{prefix}{tool}" for prefix, (_, tools) in _OFFICE_READ_TOOLS.items() for tool in tools}
    assert on_disk == listed


def test_every_string_an_office_read_tool_returns_is_a_refusal():
    """The read forms are enumerated, not patched: a string a read tool returns that the matcher does not know
    would be recorded as a read that took effect.
    """
    assert len(_READ_REFUSALS) > 25
    missed = [(tool, line, text) for tool, line, text in _READ_REFUSALS if refusal(tool, text) is None]
    assert not missed, missed
