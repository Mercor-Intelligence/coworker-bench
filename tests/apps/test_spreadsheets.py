"""Spreadsheets under concurrent callers: whole saves, no silent overwrite, stale tab indexes, no scratch
files.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

pytest.importorskip("openpyxl")
APP = Path(__file__).resolve().parents[2] / "src" / "coworker_bench" / "environment" / "apps" / "spreadsheets"
sys.path.insert(0, str(APP))
# The mount table is read on each call. Each test gets fresh folders, so nothing the app remembers
# about a file carries over from one test to the next.
ROOT = Path(tempfile.mkdtemp(prefix="spreadsheets-test-"))
os.environ["ACTOR_FS_TENANCY"] = str(ROOT / "fs_tenancy.json")

import openpyxl
from mcp_tenancy.tenancy import actor_paths
from openpyxl.utils.datetime import to_excel

needs_libreoffice = pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice (soffice) is not installed")


@pytest.fixture
def drive(tmp_path):
    """The shared drive. The agent sees it at `/`, jordan at `/filesystem`."""
    shared, jordan = tmp_path / "shared", tmp_path / "jordan"
    for folder in (shared, jordan):
        folder.mkdir()
    table = {
        "target_agent": [{"prefix": "/", "physical": str(shared)}],
        "jordan": [{"prefix": "/filesystem", "physical": str(shared)}, {"prefix": "/", "physical": str(jordan)}],
    }
    (ROOT / "fs_tenancy.json").write_text(json.dumps(table))
    return shared


def text(result) -> str:
    """A call's text: the answer, or "Error (<code>): <message>" for a refusal."""
    return " ".join(c.text for c in result.content)


def call(actor: str, tool, *args, **kwargs):
    """Call a tool as `actor`, the way the tenancy middleware would."""

    async def run():
        actor_paths.set_current_actor_id(actor)
        return await tool(*args, **kwargs)

    return run()


def answer(actor: str, tool, *args, **kwargs):
    return asyncio.run(call(actor, tool, *args, **kwargs))


def run(actor: str, tool, *args, **kwargs) -> str:
    return text(answer(actor, tool, *args, **kwargs))


def ok(actor: str, tool, *args, **kwargs) -> bool:
    """Did the call take effect?"""
    return not answer(actor, tool, *args, **kwargs).is_error


def make_xlsx(path: Path, tabs: dict[str, list[list]]) -> None:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in tabs.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(path)


def cell(path: Path, tab: str, ref: str, *, values: bool = False):
    return openpyxl.load_workbook(path, data_only=values)[tab][ref].value


def set_cell(tab: str, ref: str, value):
    from tools.edit_spreadsheet import EditSpreadsheetInput

    return lambda path: EditSpreadsheetInput(
        file_path=path, operations=[{"type": "set_cell", "sheet": tab, "cell": ref, "value": value}]
    )


def test_two_edits_at_the_same_moment_are_both_kept(drive, monkeypatch):
    """Two edits at the same moment must both be kept. Each call must load the workbook after the other has
    saved.
    """
    import tools.edit_spreadsheet as module

    make_xlsx(drive / "q.xlsx", {"S": [[1, 2]]})
    real = module.load_workbook

    def slow(*args, **kwargs):
        wb = real(*args, **kwargs)
        time.sleep(0.3)
        return wb

    monkeypatch.setattr(module, "load_workbook", slow)

    async def both():
        return await asyncio.gather(
            call("target_agent", module.edit_spreadsheet, set_cell("S", "A2", "agent")("/q.xlsx")),
            call("jordan", module.edit_spreadsheet, set_cell("S", "B2", "jordan")("/filesystem/q.xlsx")),
        )

    results = asyncio.run(both())
    assert not any(r.is_error for r in results)
    assert (cell(drive / "q.xlsx", "S", "A2"), cell(drive / "q.xlsx", "S", "B2")) == ("agent", "jordan")


def test_a_save_that_fails_halfway_leaves_the_old_workbook(drive, monkeypatch):
    """A save that fails halfway must leave the old workbook intact, not a broken file written in place."""
    from openpyxl.workbook.workbook import Workbook
    from tools.add_content_text import add_content_text

    make_xlsx(drive / "q.xlsx", {"S": [["keep"]]})
    real_save = Workbook.save

    def save_then_fail(self, target):
        real_save(self, target)
        if isinstance(target, (str, os.PathLike)):
            Path(target).write_bytes(Path(target).read_bytes()[:100])
        else:
            target.truncate(100)
        raise OSError("disk full")

    monkeypatch.setattr(Workbook, "save", save_then_fail)
    result = run("target_agent", add_content_text, "/q.xlsx", 0, "B1", "new")
    assert "Failed" in result
    assert cell(drive / "q.xlsx", "S", "A1") == "keep"
    assert os.listdir(drive) == ["q.xlsx"]


def test_create_does_not_replace_an_existing_workbook(drive):
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    make_xlsx(drive / "q.xlsx", {"S": [["the agent's numbers"]]})
    request = CreateSpreadsheetInput(
        directory="/filesystem", file_name="q.xlsx", sheets=[{"name": "Mine", "rows": [["x"]]}]
    )
    assert "already exists" in run("jordan", create_spreadsheet, request)
    assert cell(drive / "q.xlsx", "S", "A1") == "the agent's numbers"


@needs_libreoffice
def test_edits_and_reads_leave_no_scratch_files_in_the_drive(drive):
    """Edits and reads must leave no `.tmp` folder in the drive, which the grader would count as the agent's
    work.
    """
    from tools.edit_spreadsheet import edit_spreadsheet
    from tools.read_tab import ReadTabInput, read_tab

    make_xlsx(drive / "q.xlsx", {"S": [[1], [2]]})
    assert ok("target_agent", edit_spreadsheet, set_cell("S", "A3", "=SUM(A1:A2)")("/q.xlsx"))
    run("target_agent", read_tab, ReadTabInput(file_path="/q.xlsx", tab_index=0))
    assert os.listdir(drive) == ["q.xlsx"]
    assert cell(drive / "q.xlsx", "S", "A3", values=True) == 3


def test_an_edit_by_tab_index_after_someone_else_removed_a_tab_is_refused(drive):
    """After someone else removes a tab, the agent's write to tab 1 must be refused, not go into what was tab 2
    and report success.
    """
    from tools.add_content_text import add_content_text
    from tools.delete_tab import delete_tab
    from tools.list_tabs_in_spreadsheet import list_tabs_in_spreadsheet

    make_xlsx(drive / "q.xlsx", {"A": [], "B": [], "C": []})
    run("target_agent", list_tabs_in_spreadsheet, "/q.xlsx")
    assert ok("jordan", delete_tab, "/filesystem/q.xlsx", 0)

    refused = run("target_agent", add_content_text, "/q.xlsx", 1, "A1", "for B")
    assert "tabs changed since you last read it" in refused
    assert cell(drive / "q.xlsx", "C", "A1") is None

    run("target_agent", list_tabs_in_spreadsheet, "/q.xlsx")
    assert ok("target_agent", add_content_text, "/q.xlsx", 0, "A1", "for B")
    assert cell(drive / "q.xlsx", "B", "A1") == "for B"


def test_a_write_that_did_not_check_tabs_does_not_hide_someone_elses_change(drive):
    """Adding a tab must not record the workbook as the agent's latest view. The agent's later edit of tab 1
    (meant for B, now C) must be refused because it never read the tabs again.
    """
    from tools.add_content_text import add_content_text
    from tools.add_tab import AddTabInput, add_tab
    from tools.delete_tab import delete_tab
    from tools.list_tabs_in_spreadsheet import list_tabs_in_spreadsheet

    make_xlsx(drive / "q.xlsx", {"A": [], "B": [], "C": []})
    run("target_agent", list_tabs_in_spreadsheet, "/q.xlsx")
    assert ok("jordan", delete_tab, "/filesystem/q.xlsx", 0)
    assert "D" in run("target_agent", add_tab, AddTabInput(file_path="/q.xlsx", tab_name="D"))

    refused = run("target_agent", add_content_text, "/q.xlsx", 1, "A1", "for B")
    assert "tabs changed since you last read it" in refused
    assert cell(drive / "q.xlsx", "C", "A1") is None


def test_the_callers_own_write_keeps_its_view_current(drive):
    from tools.add_content_text import add_content_text
    from tools.add_tab import AddTabInput, add_tab
    from tools.list_tabs_in_spreadsheet import list_tabs_in_spreadsheet

    make_xlsx(drive / "q.xlsx", {"A": [], "B": []})
    run("target_agent", list_tabs_in_spreadsheet, "/q.xlsx")
    run("target_agent", add_tab, AddTabInput(file_path="/q.xlsx", tab_name="C"))
    assert ok("target_agent", add_content_text, "/q.xlsx", 2, "A1", "for C")
    assert cell(drive / "q.xlsx", "C", "A1") == "for C"


def make_sum_xlsx(path: Path) -> None:
    """A workbook whose B1 formula has its value stored, as LibreOffice saves it."""
    import subprocess

    make_xlsx(path.with_name("raw.xlsx"), {"S": [[1, "=SUM(A1:A3)"], [2], [3]]})
    out = path.parent / "out"
    subprocess.run(
        [
            "soffice",
            "--headless",
            "--calc",
            "--convert-to",
            "xlsx",
            "--outdir",
            str(out),
            str(path.with_name("raw.xlsx")),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    (out / "raw.xlsx").rename(path)
    path.with_name("raw.xlsx").unlink()
    out.rmdir()
    assert cell(path, "S", "B1", values=True) == 6


def make_libreoffice_hang(tmp_path: Path, monkeypatch) -> None:
    """From now on `soffice` never finishes, and the time limit is one second."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "soffice"
    fake.write_text("#!/bin/sh\nexec sleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("LIBREOFFICE_TIMEOUT", "1")


@needs_libreoffice
def test_filtering_keeps_the_values_of_formulas(drive):
    from tools.edit_spreadsheet import edit_spreadsheet
    from tools.filter_tab import FilterTabInput, filter_tab

    make_xlsx(drive / "q.xlsx", {"S": [["n"], [1], [2], [3]]})
    assert ok("target_agent", edit_spreadsheet, set_cell("S", "B5", "=SUM(A2:A4)")("/q.xlsx"))
    assert cell(drive / "q.xlsx", "S", "B5", values=True) == 6

    run(
        "target_agent",
        filter_tab,
        FilterTabInput(
            file_path="/q.xlsx", tab_index=0, filters=[{"column": "A", "operator": "greater_than", "value": 1}]
        ),
    )
    assert openpyxl.load_workbook(drive / "q.xlsx")["S"].auto_filter.ref  # the filter was saved
    assert cell(drive / "q.xlsx", "S", "B5", values=True) == 6


@needs_libreoffice
def test_adding_a_chart_keeps_the_values_of_formulas(drive):
    import zipfile

    from tools.create_chart import CreateChartInput, create_chart

    make_sum_xlsx(drive / "q.xlsx")
    result = run(
        "target_agent",
        create_chart,
        CreateChartInput(
            file_path="/q.xlsx",
            sheet="S",
            data_range="A1:A3",
            chart_type="bar",
            position="D2",
            categories_column=0,
            include_header=False,
        ),
    )
    assert json.loads(result)["chart_type"] == "bar"
    assert cell(drive / "q.xlsx", "S", "B1", values=True) == 6
    with zipfile.ZipFile(drive / "q.xlsx") as z:
        assert any(name.startswith("xl/charts/chart") for name in z.namelist())


@needs_libreoffice
def test_an_edit_whose_values_cannot_be_calculated_fails_and_changes_nothing(drive, tmp_path, monkeypatch):
    """When the recalculation times out, the tool must fail and change nothing, not say success and leave every
    formula with no value.
    """
    from tools.edit_spreadsheet import edit_spreadsheet

    make_sum_xlsx(drive / "q.xlsx")
    make_libreoffice_hang(tmp_path, monkeypatch)

    result = run("target_agent", edit_spreadsheet, set_cell("S", "C1", "new")("/q.xlsx"))
    assert result.startswith("Error (unavailable): ") and "longer than 1s" in result
    assert cell(drive / "q.xlsx", "S", "C1") is None
    assert cell(drive / "q.xlsx", "S", "B1", values=True) == 6
    assert os.listdir(drive) == ["q.xlsx"]


def test_an_edit_without_libreoffice_fails_instead_of_saving_formulas_with_no_values(drive, monkeypatch):
    """With no soffice, an edit must fail, not save a formula with its value missing and report success."""
    from tools.add_content_text import add_content_text

    monkeypatch.setenv("PATH", "")
    make_xlsx(drive / "q.xlsx", {"S": [[1], [2]]})
    result = run("target_agent", add_content_text, "/q.xlsx", 0, "A3", "=SUM(A1:A2)")
    assert result.startswith("Error (unavailable): ") and "not installed" in result
    assert cell(drive / "q.xlsx", "S", "A3") is None


def test_deleting_a_missing_workbook_says_not_found(drive):
    from tools.delete_spreadsheet import delete_spreadsheet

    assert run("target_agent", delete_spreadsheet, "/nope.xlsx") == "Error (not_found): File not found: /nope.xlsx"
    (drive / "dir.xlsx").mkdir()
    assert run("target_agent", delete_spreadsheet, "/dir.xlsx").endswith("Not a file: /dir.xlsx")
    make_xlsx(drive / "r.xlsx", {"T": [["a"]]})
    assert ok("target_agent", delete_spreadsheet, "/r.xlsx")
    assert not (drive / "r.xlsx").exists()


def _tabs(path: Path) -> list[str]:
    return openpyxl.load_workbook(path).sheetnames


def test_create_refuses_tab_names_that_differ_only_by_case(drive):
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    request = CreateSpreadsheetInput(directory="/", file_name="a.xlsx", sheets=[{"name": "Sales"}, {"name": "sales"}])
    result = run("target_agent", create_spreadsheet, request)
    assert "Duplicate sheet name 'sales'" in result
    assert not (drive / "a.xlsx").exists()


def test_add_tab_refuses_a_name_that_differs_only_by_case(drive):
    from tools.add_tab import AddTabInput, add_tab

    make_xlsx(drive / "b.xlsx", {"Sales": [["x"]]})
    result = run("target_agent", add_tab, AddTabInput(file_path="/b.xlsx", tab_name="sales"))
    assert "already exists" in result and "'Sales'" in result
    assert _tabs(drive / "b.xlsx") == ["Sales"]


def _edit(path: str, *operations: dict):
    from tools.edit_spreadsheet import EditSpreadsheetInput, edit_spreadsheet

    return answer("target_agent", edit_spreadsheet, EditSpreadsheetInput(file_path=path, operations=list(operations)))


@needs_libreoffice
def test_edit_finds_a_tab_by_name_whatever_its_case(drive):
    make_xlsx(drive / "q.xlsx", {"Data": [["k", "v"], ["a", 1]], "Spare": [["x"]]})
    result = _edit(
        "/q.xlsx",
        {"type": "set_cell", "sheet": "data", "cell": "B2", "value": 99},
        {"type": "append_rows", "sheet": "DATA", "rows": [["b", 2]]},
        {"type": "format_cells", "sheet": "spare", "range": "A1", "font_bold": True},
    )
    assert not result.is_error, text(result)
    assert _tabs(drive / "q.xlsx") == ["Data", "Spare"]
    assert cell(drive / "q.xlsx", "Data", "B2") == 99
    assert cell(drive / "q.xlsx", "Data", "A3") == "b"


def test_set_cell_on_a_missing_tab_is_refused(drive):
    make_xlsx(drive / "q.xlsx", {"Data": [["x"]]})
    result = _edit("/q.xlsx", {"type": "set_cell", "sheet": "Totals", "cell": "A1", "value": 5})
    assert result.is_error and text(result).startswith("Error (not_found)"), text(result)
    assert "Data" in text(result)
    assert _tabs(drive / "q.xlsx") == ["Data"]


@needs_libreoffice
def test_append_rows_still_makes_a_missing_tab(drive):
    make_xlsx(drive / "q.xlsx", {"Data": [["x"]]})
    assert not _edit("/q.xlsx", {"type": "append_rows", "sheet": "Log", "rows": [["first"]]}).is_error
    assert _tabs(drive / "q.xlsx") == ["Data", "Log"]


def test_rename_to_a_case_variant_of_another_tab_is_refused(drive):
    make_xlsx(drive / "q.xlsx", {"Data": [["x"]], "Spare": [["y"]]})
    result = _edit("/q.xlsx", {"type": "rename_sheet", "sheet": "Spare", "new_name": "data"})
    assert result.is_error and text(result).startswith("Error (conflict)"), text(result)
    assert "'Data'" in text(result)
    assert _tabs(drive / "q.xlsx") == ["Data", "Spare"]


@needs_libreoffice
def test_rename_a_tab_to_a_case_variant_of_its_own_name(drive):
    make_xlsx(drive / "q.xlsx", {"Data": [["x"]], "Spare": [["y"]]})
    result = _edit("/q.xlsx", {"type": "rename_sheet", "sheet": "data", "new_name": "DATA"})
    assert not result.is_error, text(result)
    assert _tabs(drive / "q.xlsx") == ["DATA", "Spare"]


@needs_libreoffice
@pytest.mark.parametrize("number_format", ["General", "yyyy-mm-dd"])
def test_today_and_now_are_the_worlds_date_and_time(drive, tmp_path, monkeypatch, number_format):
    """TODAY() and NOW() read the world's clock, not the host's, so a workbook's numbers do not change with the
    day it runs on.
    """
    from datetime import datetime

    observations = tmp_path / "coordinator" / "checkpoint_observations"
    observations.mkdir(parents=True)
    clock = {"mode": "virtual", "virtual_now": "2031-03-10T23:30:00-05:00", "time_zone": "America/New_York"}
    (observations / "clock.json").write_text(json.dumps(clock))
    monkeypatch.setenv("COORDINATOR_ROOT", str(tmp_path / "coordinator"))
    make_xlsx(drive / "q.xlsx", {"S": [["x"]]})
    formulas = ["=TODAY()", "=ROUND((NOW()-TODAY())*24*60,0)", '="TODAY()="&TEXT(TODAY(),"yyyy-mm-dd")']
    result = _edit(
        "/q.xlsx",
        {"type": "set_number_format", "sheet": "S", "range": "B1", "format": number_format},
        *(
            {"type": "set_cell", "sheet": "S", "cell": ref, "value": formula}
            for ref, formula in zip(("B1", "C1", "D1"), formulas)
        ),
    )
    assert not result.is_error, text(result)
    path = drive / "q.xlsx"
    today = cell(path, "S", "B1", values=True)
    if isinstance(today, datetime):
        today = to_excel(today)
    assert today == to_excel(datetime(2031, 3, 11))
    assert cell(path, "S", "C1", values=True) == 30
    assert cell(path, "S", "D1", values=True) == "TODAY()=2031-03-11"
    # The formulas are kept as written; a TODAY() inside quotes is text.
    assert [cell(path, "S", ref) for ref in ("B1", "C1", "D1")] == formulas


def test_a_shared_formula_with_today_keeps_its_sheet_whole():
    """A shared formula writes its copies as `<f t="shared" si="0"/>`, with no closing tag. Each TODAY() is
    pinned and unpinned in its own formula; the copies and the cells between are kept.
    """
    import zipfile
    from datetime import datetime
    from io import BytesIO
    from xml.etree import ElementTree

    from utils.world_dates import pin_dates, unpin_dates

    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="1"><c r="A1"><f t="shared" ref="A1:A3" si="0">TODAY()+ROW()</f><v>1</v></c></row>'
        '<row r="2"><c r="A2"><f t="shared" si="0"/><v>2</v></c></row>'
        '<row r="3"><c r="A3"><f t="shared" si="0"/><v>3</v></c><c r="B3"><f>TODAY()</f><v>4</v></c></row>'
        "</sheetData></worksheet>"
    )
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    pinned = pin_dates(buffer.getvalue(), datetime(2031, 3, 11, 9, 30))
    text = zipfile.ZipFile(BytesIO(pinned)).read("xl/worksheets/sheet1.xml").decode()
    ElementTree.fromstring(text)  # still well-formed XML
    assert text.count('<f t="shared" si="0"/>') == 2
    assert text.count('DATE(2031,3,11)+N("world:today")') == 2
    restored = zipfile.ZipFile(BytesIO(unpin_dates(pinned))).read("xl/worksheets/sheet1.xml").decode()
    assert restored == sheet


def test_create_refuses_a_tab_name_over_31_characters(drive):
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    request = CreateSpreadsheetInput(directory="/", file_name="c.xlsx", sheets=[{"name": "x" * 40}])
    assert "cannot exceed 31 characters" in run("target_agent", create_spreadsheet, request)
    assert not (drive / "c.xlsx").exists()


@pytest.mark.parametrize("bad", list("/\\?*[]:"))
def test_create_and_add_tab_refuse_the_characters_excel_forbids(drive, bad):
    from tools.add_tab import AddTabInput, add_tab
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    request = CreateSpreadsheetInput(directory="/", file_name="d.xlsx", sheets=[{"name": f"a{bad}b"}])
    assert f"cannot contain '{bad}'" in run("target_agent", create_spreadsheet, request)
    assert not (drive / "d.xlsx").exists()

    make_xlsx(drive / "e.xlsx", {"S": [["x"]]})
    assert f"cannot contain '{bad}'" in run(
        "target_agent", add_tab, AddTabInput(file_path="/e.xlsx", tab_name=f"a{bad}b")
    )
    assert _tabs(drive / "e.xlsx") == ["S"]


def test_distinct_tab_names_are_kept_as_given(drive):
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    request = CreateSpreadsheetInput(directory="/", file_name="f.xlsx", sheets=[{"name": "Sales"}, {"name": "Costs"}])
    run("target_agent", create_spreadsheet, request)
    assert _tabs(drive / "f.xlsx") == ["Sales", "Costs"]


@pytest.fixture
def zip_codes(drive):
    make_xlsx(drive / "z.xlsx", {"S": [["zip", "n"], ["02134", 5], ["2134", "x"], [2134, "y"], ["90210", 7]]})


def _filter(operator: str, value: str, column: str = "zip") -> str:
    from tools.filter_tab import FilterTabInput, filter_tab

    request = FilterTabInput(
        file_path="/z.xlsx", tab_index=0, filters=[{"column": column, "operator": operator, "value": value}]
    )
    return run("target_agent", filter_tab, request)


def test_equals_compares_a_text_cell_as_text(drive, zip_codes):
    out = _filter("equals", "2134")
    assert "Rows matched: 2/4" in out  # the text "2134" and the number 2134
    assert "02134" not in out


def test_not_equals_keeps_a_text_cell_with_a_leading_zero(drive, zip_codes):
    out = _filter("not_equals", "2134")
    assert "02134" in out and "90210" in out


def test_equals_still_compares_numeric_cells_as_numbers(drive, zip_codes):
    assert "Rows matched: 1/4" in _filter("equals", "7.0", column="n")
    assert "Rows matched: 3/4" in _filter("not_equals", "7", column="n")


@needs_libreoffice
def test_a_cleared_date_cell_answers_the_old_value_in_its_data(drive):
    from datetime import datetime

    from tools.delete_content_cell import delete_content_cell

    make_xlsx(drive / "q.xlsx", {"S": [[datetime(2025, 3, 3, 9, 30)]]})
    cleared = answer("target_agent", delete_content_cell, "/q.xlsx", 0, "A1").structured_content["data"]
    assert cleared == {"cell": "A1", "tab_index": 0, "file_path": "/q.xlsx", "old_value": "2025-03-03T09:30:00"}


def test_a_path_under_none_of_the_callers_mounts_still_fails_the_call(drive):
    from tools.list_tabs_in_spreadsheet import list_tabs_in_spreadsheet

    make_xlsx(drive / "q.xlsx", {"S": [[1]]})
    assert (
        run("target_agent", list_tabs_in_spreadsheet, "/nope.xlsx") == "Error (not_found): File not found: /nope.xlsx"
    )
    refused = answer("stranger", list_tabs_in_spreadsheet, "/q.xlsx")
    assert refused.is_error and refused.structured_content["error"]["code"] == "not_found", text(refused)


# The agent's code can write the shared drive while a call runs; this app runs as root. `outside`
# stands in for the world's private app data.


@pytest.fixture
def outside(tmp_path):
    folder = tmp_path / "apps_data"
    folder.mkdir()
    make_xlsx(folder / "secret.xlsx", {"SecretTab": [["SECRET"]]})
    (folder / "secret.csv").write_text("name\nSECRET\n")
    return folder


def swap_after_check(monkeypatch, path: Path, target: Path) -> None:
    """Let the path check pass on what is there, then put a symlink to `target` in its place."""
    from mcp_tenancy import tenancy

    real = tenancy.resolve_virtual_path

    def resolve_then_swap(*args, **kwargs):
        resolved = real(*args, **kwargs)
        if not path.is_symlink():
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            path.symlink_to(target)
        return resolved

    monkeypatch.setattr(tenancy, "resolve_virtual_path", resolve_then_swap)


def _tabs_of(path: Path) -> list[str]:
    return openpyxl.load_workbook(path).sheetnames


def test_reads_refuse_a_file_swapped_for_a_link_after_the_check(drive, outside, monkeypatch):
    from tools.list_tabs_in_spreadsheet import list_tabs_in_spreadsheet
    from tools.read_csv import ReadCsvInput, read_csv
    from tools.read_tab import ReadTabInput, read_tab

    for tool, make_call, name, target in [
        (read_tab, lambda: ReadTabInput(file_path="/q.xlsx", tab_index=0), "q.xlsx", "secret.xlsx"),
        (list_tabs_in_spreadsheet, lambda: "/q.xlsx", "q.xlsx", "secret.xlsx"),
        (read_csv, lambda: ReadCsvInput(file_path="/q.csv"), "q.csv", "secret.csv"),
    ]:
        make_xlsx(drive / "q.xlsx", {"Mine": [["mine"]]})
        (drive / "q.csv").write_text("name\nmine\n")
        with monkeypatch.context() as m:
            swap_after_check(m, drive / name, outside / target)
            try:
                result = run("target_agent", tool, make_call())
            except Exception as exc:  # noqa: BLE001 - a failed call is a refusal too
                result = repr(exc)
        assert "SECRET" not in str(result) and "SecretTab" not in str(result), (tool, result)
        for leftover in (drive / "q.xlsx", drive / "q.csv"):
            leftover.unlink()


def test_writes_refuse_a_file_swapped_for_a_link_after_the_check(drive, outside, monkeypatch):
    from tools.add_tab import AddTabInput, add_tab
    from tools.edit_spreadsheet import edit_spreadsheet

    for tool, request in [
        (add_tab, AddTabInput(file_path="/q.xlsx", tab_name="Added")),
        (edit_spreadsheet, set_cell("SecretTab", "A1", "overwritten")("/q.xlsx")),
    ]:
        make_xlsx(drive / "q.xlsx", {"SecretTab": [["mine"]]})
        with monkeypatch.context() as m:
            swap_after_check(m, drive / "q.xlsx", outside / "secret.xlsx")
            try:
                result = run("target_agent", tool, request)
            except Exception as exc:  # noqa: BLE001
                result = repr(exc)
        assert "success" not in str(result), (tool, result)
        assert _tabs_of(outside / "secret.xlsx") == ["SecretTab"]
        assert cell(outside / "secret.xlsx", "SecretTab", "A1") == "SECRET"
        (drive / "q.xlsx").unlink()


def test_create_and_delete_refuse_a_folder_swapped_for_a_link_after_the_check(drive, outside, monkeypatch):
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet
    from tools.delete_spreadsheet import delete_spreadsheet

    (drive / "reports").mkdir()
    request = CreateSpreadsheetInput(
        directory="/reports", file_name="new.xlsx", sheets=[{"name": "S", "rows": [["x"]]}]
    )
    with monkeypatch.context() as m:
        swap_after_check(m, drive / "reports", outside)
        try:
            run("target_agent", create_spreadsheet, request)
        except Exception:  # noqa: BLE001
            pass
    assert not (outside / "new.xlsx").exists()

    (drive / "reports").unlink()
    (drive / "reports").mkdir()
    make_xlsx(drive / "reports" / "secret.xlsx", {"Mine": [["mine"]]})
    with monkeypatch.context() as m:
        swap_after_check(m, drive / "reports", outside)
        try:
            run("target_agent", delete_spreadsheet, "/reports/secret.xlsx")
        except Exception:  # noqa: BLE001
            pass
    assert (outside / "secret.xlsx").exists()


@needs_libreoffice
def test_ordinary_files_and_links_inside_the_drive_still_work(drive):
    from tools.add_tab import AddTabInput, add_tab
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet
    from tools.delete_spreadsheet import delete_spreadsheet
    from tools.list_tabs_in_spreadsheet import list_tabs_in_spreadsheet
    from tools.read_csv import ReadCsvInput, read_csv
    from tools.read_tab import ReadTabInput, read_tab

    (drive / "real").mkdir()
    (drive / "alias").symlink_to(drive / "real")
    make_xlsx(drive / "real" / "q.xlsx", {"S": [["inside"]]})
    (drive / "real" / "q.csv").write_text("name\ninside\n")
    assert "inside" in run("target_agent", read_tab, ReadTabInput(file_path="/alias/q.xlsx", tab_index=0))
    assert "inside" in run("target_agent", read_csv, ReadCsvInput(file_path="/alias/q.csv"))
    assert ok("target_agent", add_tab, AddTabInput(file_path="/alias/q.xlsx", tab_name="T"))
    assert _tabs_of(drive / "real" / "q.xlsx") == ["S", "T"]
    assert "T" in run("target_agent", list_tabs_in_spreadsheet, "/alias/q.xlsx")
    request = CreateSpreadsheetInput(
        directory="/alias/new", file_name="n.xlsx", sheets=[{"name": "N", "rows": [["x"]]}]
    )
    assert ok("target_agent", create_spreadsheet, request)
    assert _tabs_of(drive / "real" / "new" / "n.xlsx") == ["N"]
    assert oct((drive / "real" / "new" / "n.xlsx").stat().st_mode & 0o777) == "0o644"
    assert ok("target_agent", delete_spreadsheet, "/alias/new/n.xlsx")
    assert not (drive / "real" / "new" / "n.xlsx").exists()


@needs_libreoffice
def test_an_image_added_from_the_drive_is_saved_into_the_workbook(drive):
    import io
    import zipfile

    from PIL import Image as PILImage
    from tools.edit_spreadsheet import EditSpreadsheetInput, edit_spreadsheet

    picture = io.BytesIO()
    PILImage.new("RGB", (4, 3), "red").save(picture, format="PNG")
    (drive / "logo.png").write_bytes(picture.getvalue())
    make_xlsx(drive / "q.xlsx", {"S": [["x"]]})
    request = EditSpreadsheetInput(
        file_path="/q.xlsx", operations=[{"type": "add_image", "sheet": "S", "image_path": "/logo.png", "cell": "B2"}]
    )
    assert ok("target_agent", edit_spreadsheet, request)
    with zipfile.ZipFile(drive / "q.xlsx") as saved:
        media = [n for n in saved.namelist() if n.startswith("xl/media/")]
        assert len(media) == 1
        assert PILImage.open(io.BytesIO(saved.read(media[0]))).size == (4, 3)
    assert len(openpyxl.load_workbook(drive / "q.xlsx")["S"]._images) == 1


# In an xlsx file CONCAT is stored as `_xlfn.CONCAT`. Without the prefix Excel and LibreOffice read
# an unknown name, and the cell's value is #NAME?. The caller writes and reads the names Excel shows.

NEWER = {
    "B1": ("=CONCAT(A1,A2)", "=_xlfn.CONCAT(A1,A2)", "ab"),
    "B2": ('=TEXTJOIN("-",1,A1:A2)', '=_xlfn.TEXTJOIN("-",1,A1:A2)', "a-b"),
    "B3": ('=ifs(C1>1,"big",C1<=1,"small")', '=_xlfn.IFS(C1>1,"big",C1<=1,"small")', "small"),
    "B4": ('=MAXIFS(C1:C2,A1:A2,"b")', '=_xlfn.MAXIFS(C1:C2,A1:A2,"b")', 2),
    "B5": ("=DAYS(DATE(2031,3,11),DATE(2031,3,1))", "=_xlfn.DAYS(DATE(2031,3,11),DATE(2031,3,1))", 10),
    "B6": ("=SUM(C1:C2)", "=SUM(C1:C2)", 3),
}


@needs_libreoffice
def test_a_function_newer_than_excel_2007_is_stored_with_its_value(drive):
    from tools.add_content_text import add_content_text
    from tools.read_tab import ReadTabInput, read_tab

    make_xlsx(drive / "n.xlsx", {"S": [["a", None, 1], ["b", None, 2]]})
    for ref, (written, _, _) in NEWER.items():
        assert ok("target_agent", add_content_text, "/n.xlsx", 0, ref, written), ref
    # LibreOffice knows XLOOKUP from 24.8 on (an older one keeps it as an unknown name, in lower case),
    # so here only its stored form is checked.
    assert ok("target_agent", add_content_text, "/n.xlsx", 0, "B7", '=XLOOKUP("b",A1:A2,C1:C2)')

    path = drive / "n.xlsx"
    assert {ref: cell(path, "S", ref, values=True) for ref in NEWER} == {ref: v for ref, (_, _, v) in NEWER.items()}
    assert {ref: cell(path, "S", ref) for ref in NEWER} == {ref: s for ref, (_, s, _) in NEWER.items()}
    assert cell(path, "S", "B7").upper() == '=_XLFN.XLOOKUP("B",A1:A2,C1:C2)'

    read = answer("target_agent", read_tab, ReadTabInput(file_path="/n.xlsx", tab_index=0, include_formulas=True))
    formulas = read.structured_content["data"]["formulas"]
    assert formulas["B1"] == "=CONCAT(A1,A2)" and formulas["B3"] == '=IFS(C1>1,"big",C1<=1,"small")'
    assert formulas["B7"].upper() == '=XLOOKUP("B",A1:A2,C1:C2)'
    assert "_xlfn" not in text(read)
    one = answer(
        "target_agent", read_tab, ReadTabInput(file_path="/n.xlsx", tab_index=0, cell_range="B2", include_formulas=True)
    )
    assert one.structured_content["data"]["formula"] == '=TEXTJOIN("-",1,A1:A2)'
    refused = run("target_agent", add_content_text, "/n.xlsx", 0, "B1", "x")
    assert "'=CONCAT(A1,A2)'" in refused and "_xlfn" not in refused


@needs_libreoffice
def test_a_formula_cannot_fetch_a_url_when_the_workbook_is_calculated(drive):
    """WEBSERVICE and IMAGE stay unknown names however they are written, so LibreOffice, which calculates the
    workbook inside the world, never fetches the address.
    """
    import http.server
    import threading

    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"secret")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/x"
    try:
        from tools.add_content_text import add_content_text

        make_xlsx(drive / "w.xlsx", {"S": [["a"]]})
        for ref, written in {
            "B1": f'=WEBSERVICE("{url}")',
            "B2": f'=_xlfn.WEBSERVICE("{url}")',
            "B3": f'=_xlfn._xlws.webservice("{url}")',
            "B4": f'=_xlfn.IMAGE("{url}")',
        }.items():
            assert ok("target_agent", add_content_text, "/w.xlsx", 0, ref, written), ref
        path = drive / "w.xlsx"
        values = [cell(path, "S", ref, values=True) for ref in ("B1", "B2", "B3", "B4")]
    finally:
        server.shutdown()
    assert hits == []
    assert "secret" not in values
    assert all("_xlfn" not in cell(path, "S", ref) for ref in ("B1", "B2", "B3", "B4"))


@needs_libreoffice
def test_a_new_workbook_gets_the_prefix_too(drive):
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    request = CreateSpreadsheetInput(
        directory="/", file_name="c.xlsx", sheets=[{"name": "S", "rows": [["a", "b", "=CONCAT(A1,B1)"]]}]
    )
    assert ok("target_agent", create_spreadsheet, request)
    assert cell(drive / "c.xlsx", "S", "C1") == "=_xlfn.CONCAT(A1,B1)"
    assert cell(drive / "c.xlsx", "S", "C1", values=True) == "ab"


@needs_libreoffice
def test_a_function_stored_without_the_prefix_is_calculated(drive):
    """NETWORKDAYS.INTL is stored as written, prefix or not, so LibreOffice calculates it. 2026-01-05 (46027)
    to 2026-01-16 (46038): ten weekdays; with only Sunday off (11), eleven days.
    """
    import datetime

    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    row = [
        "=NETWORKDAYS(46027,46038)",
        "=NETWORKDAYS.INTL(46027,46038,11)",
        "=_xlfn.NETWORKDAYS.INTL(46027,46038,11)",
        "=WORKDAY.INTL(46027,5,11)",
    ]
    request = CreateSpreadsheetInput(directory="/", file_name="d.xlsx", sheets=[{"name": "S", "rows": [row]}])
    assert ok("target_agent", create_spreadsheet, request)
    path = drive / "d.xlsx"
    assert [cell(path, "S", ref, values=True) for ref in ("A1", "B1", "C1")] == [10, 11, 11]
    assert cell(path, "S", "C1") == "=NETWORKDAYS.INTL(46027,46038,11)"
    assert cell(path, "S", "D1", values=True) in (46032, datetime.datetime(2026, 1, 10))


def test_the_prefix_is_added_only_to_a_newer_function_called_outside_quotes():
    from utils.new_functions import natural_formula, stored_formula

    cases = {
        '=CONCAT(A1,"IFS(")': '=_xlfn.CONCAT(A1,"IFS(")',  # text in quotes stays text
        "='DAYS(x)'!A1+DAYS(B1,C1)": "='DAYS(x)'!A1+_xlfn.DAYS(B1,C1)",  # so does a quoted sheet name
        "=_xlfn.CONCAT(A1)": "=_xlfn.CONCAT(A1)",  # already prefixed
        "=FILTER(A1:A9,B1:B9>0)": "=_xlfn._xlws.FILTER(A1:A9,B1:B9>0)",
        "=T.DIST.2T(1,2)+T.DIST(1,2,TRUE)": "=_xlfn.T.DIST.2T(1,2)+_xlfn.T.DIST(1,2,TRUE)",
        "=STDEV.S(A:A)+STDEV(A:A)": "=_xlfn.STDEV.S(A:A)+STDEV(A:A)",  # STDEV is an old function
        "=MYDAYS(A1)+DAYS360(A1,B1)": "=MYDAYS(A1)+DAYS360(A1,B1)",  # other names that contain one
        "=IFS": "=IFS",  # a name, not a call
        '=WEBSERVICE("u")': '=WEBSERVICE("u")',  # fetches a URL: never prefixed
        '=_xlfn.WEBSERVICE("u")+_xlfn.IMAGE("u")': '=WEBSERVICE("u")+IMAGE("u")',  # nor kept prefixed
        # The xlsx format stores these four without the prefix, and so does the older name each contains.
        "=NETWORKDAYS(A1,A2)+NETWORKDAYS.INTL(A1,A2,11)": "=NETWORKDAYS(A1,A2)+NETWORKDAYS.INTL(A1,A2,11)",
        "=WORKDAY(A1,3)+WORKDAY.INTL(A1,3,11)": "=WORKDAY(A1,3)+WORKDAY.INTL(A1,3,11)",
        "=ISO.CEILING(A1,2)+ECMA.CEILING(A1,2)+CEILING(A1,2)": "=ISO.CEILING(A1,2)+ECMA.CEILING(A1,2)+CEILING(A1,2)",
        "=_xlfn.NETWORKDAYS.INTL(A1,A2)+_xlfn.workday.intl(A1,3)": "=NETWORKDAYS.INTL(A1,A2)+workday.intl(A1,3)",
        '=REGEXTEST(A1,"b")&REGEXREPLACE(A1,"b","x")&REGEXEXTRACT(A1,"b")': '=_xlfn.REGEXTEST(A1,"b")&_xlfn.REGEXREPLACE(A1,"b","x")&_xlfn.REGEXEXTRACT(A1,"b")',
        '=PY(0,0)&PYTHON_STR(A1)&FIELDVALUE(A1,"x")': '=_xlfn._xlws.PY(0,0)&_xlfn.PYTHON_STR(A1)&_xlfn.FIELDVALUE(A1,"x")',
    }
    assert {f: stored_formula(f) for f in cases} == cases
    for written, stored in cases.items():
        assert natural_formula(stored) == natural_formula(written)
    assert natural_formula('=_xlfn._xlws.SORT(A1:A3)&"_xlfn.x"') == '=SORT(A1:A3)&"_xlfn.x"'


def test_a_folder_that_runs_through_a_file_is_refused_as_bad_input(drive):
    """A name on the way to the folder is a file: the call is refused on `directory`, naming the file, not
    answered as a failure of the app.
    """
    from tools.create_spreadsheet import CreateSpreadsheetInput, create_spreadsheet

    (drive / "a.txt").write_text("x")
    request = CreateSpreadsheetInput(directory="/a.txt/sub", file_name="t.xlsx", sheets=[{"name": "S"}])
    refused = answer("target_agent", create_spreadsheet, request)
    assert refused.is_error
    assert refused.structured_content["error"] == {
        "code": "invalid_input",
        "message": "Cannot make the folder /a.txt/sub: /a.txt is a file, not a folder.",
        "field": "input.directory",
    }
    assert (drive / "a.txt").read_text() == "x"


def _crafted(path: Path, *, sheet_xml=None, move_sheet_to=None) -> bytes:
    import zipfile
    from io import BytesIO

    make_xlsx(path, {"S": [["a"]]})
    out = BytesIO()
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info)
            name = info.filename
            if name == "xl/worksheets/sheet1.xml" and sheet_xml:
                data = sheet_xml(data.decode()).encode()
            if move_sheet_to:
                if name == "xl/worksheets/sheet1.xml":
                    name = move_sheet_to
                elif name in ("xl/_rels/workbook.xml.rels", "[Content_Types].xml"):
                    data = data.replace(b"worksheets/sheet1.xml", move_sheet_to.removeprefix("xl/").encode())
            target.writestr(name, data)
    path.write_bytes(out.getvalue())
    return out.getvalue()


def _with_formula(formula_xml: str):
    return lambda xml: xml.replace("</row>", f'<c r="B1">{formula_xml}</c></row>', 1)


URL = "http://127.0.0.1:9/x"
# Ways to keep a prefixed WEBSERVICE out of sight of a regex over the raw XML.
HIDDEN_NETWORK_CALLS = {
    "a character reference": _with_formula(f'<f>_xlfn&#46;WEBSERVICE("{URL}")</f>'),
    "a namespace prefix on <f>": lambda xml: _with_formula(
        f'<x:f xmlns:x="{xml.split("xmlns=")[1].split(chr(34))[1]}">_xlfn.IMAGE("{URL}")</x:f>'
    )(xml),
}


@pytest.mark.parametrize("how", sorted(HIDDEN_NETWORK_CALLS))
def test_a_hidden_network_call_is_found_by_the_xml_parser(tmp_path, how):
    from utils.new_functions import NetworkFunctionError, network_calls, with_prefixes

    xlsx = _crafted(tmp_path / "w.xlsx", sheet_xml=HIDDEN_NETWORK_CALLS[how])
    assert network_calls(xlsx) == ["xl/worksheets/sheet1.xml"]
    with pytest.raises(NetworkFunctionError):
        with_prefixes(xlsx)


def test_a_network_call_in_a_sheet_outside_the_worksheets_folder_is_found(tmp_path):
    from utils.new_functions import network_calls

    sheet = _with_formula(f'<f>_xlfn.WEBSERVICE("{URL}")</f>')
    xlsx = _crafted(tmp_path / "w.xlsx", sheet_xml=sheet, move_sheet_to="xl/elsewhere/sheet1.xml")
    assert network_calls(xlsx) == ["xl/elsewhere/sheet1.xml"]


def test_a_network_function_named_in_quoted_text_is_not_a_call(tmp_path):
    from utils.new_functions import network_calls, with_prefixes

    xlsx = _crafted(tmp_path / "w.xlsx", sheet_xml=_with_formula('<f>CONCATENATE("_xlfn.WEBSERVICE(",A1)</f>'))
    assert network_calls(xlsx) == []
    with_prefixes(xlsx)


@needs_libreoffice
@pytest.mark.parametrize("how", sorted(HIDDEN_NETWORK_CALLS))
def test_a_hidden_network_call_is_not_calculated(tmp_path, how):
    from utils.helpers import RecalculationError, recalculated

    with pytest.raises(RecalculationError, match="WEBSERVICE or IMAGE"):
        recalculated(_crafted(tmp_path / "w.xlsx", sheet_xml=HIDDEN_NETWORK_CALLS[how]))


def test_libreoffice_runs_with_a_private_profile_that_updates_no_link(monkeypatch):
    import subprocess
    import xml.etree.ElementTree as ElementTree

    from utils import helpers

    seen = {}

    class Stop(Exception):
        pass

    def fake_popen(command, **kwargs):
        seen["command"] = command
        raise Stop

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    with pytest.raises(Stop):
        helpers._libreoffice_recalculated(b"")
    profile = helpers.libreoffice_profile()
    assert f"-env:UserInstallation={profile.as_uri()}" in seen["command"]
    assert (profile.stat().st_mode & 0o777) == 0o700
    items = ElementTree.parse(profile / "user" / "registrymodifications.xcu").getroot()
    settings = {
        (
            item.get("{http://openoffice.org/2001/registry}path"),
            prop.get("{http://openoffice.org/2001/registry}name"),
        ): prop.findtext("value")
        for item in items
        for prop in item
    }
    assert settings[("/org.openoffice.Office.Calc/Content/Update", "Link")] == "1"  # never
    assert settings[("/org.openoffice.Office.Common/Security/Scripting", "BlockUntrustedRefererLinks")] == "true"


def test_a_workbook_part_over_the_size_limit_is_refused_unread(tmp_path, monkeypatch):
    import zipfile

    from utils import world_dates

    xlsx = _crafted(tmp_path / "w.xlsx", sheet_xml=lambda xml: xml.replace("</row>", "</row>" + " " * 5000, 1))
    monkeypatch.setattr(world_dates, "MAX_PART_BYTES", 4096)
    with pytest.raises(zipfile.BadZipFile, match="over the 4096-byte limit"):
        world_dates.pin_dates(xlsx, __import__("datetime").datetime(2027, 1, 5))
    # A header that understates the part's size changes nothing.
    with zipfile.ZipFile(tmp_path / "w.xlsx") as book:
        info = book.getinfo("xl/worksheets/sheet1.xml")
        info.file_size = 10
        with pytest.raises(zipfile.BadZipFile):
            world_dates.read_part(book, info)
