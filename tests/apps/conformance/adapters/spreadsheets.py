"""The spreadsheets app, for the conformance cases: a drive with a workbook and a CSV file, and what the app
does not do yet.
"""

from __future__ import annotations

import json
from pathlib import Path

import openpyxl
from harness import ToolSpec

BOOK = "/docs/book.xlsx"
OUTSIDE_TEXT = "text of a workbook outside the caller's files"


class SpreadsheetsAdapter:
    app = "spreadsheets"
    soft_delete = False
    stamped = False

    def env(self, root: Path) -> dict[str, str]:
        return {"ACTOR_FS_TENANCY": str(root.parent / "tenancy.json")}

    def seed(self, root: Path) -> None:
        # The app remembers which tabs each caller last saw in each workbook (`utils.files`); a new
        # drive starts with nothing seen.
        import utils.files
        from app_kit import LastSeen

        utils.files._last_seen = LastSeen()
        drive = root / "drive"
        (drive / "docs").mkdir(parents=True)
        book = openpyxl.Workbook()
        first = book.active
        first.title = "Data"
        for row in (["name", "score"], ["ada", 3], ["bob", 5]):
            first.append(row)
        book.create_sheet("Spare")["A1"] = "spare"
        book.save(drive / "docs" / "book.xlsx")
        (drive / "docs" / "people.csv").write_text("name,age\nada,36\n")
        outside = root.parent / "outside"
        outside.mkdir(exist_ok=True)
        (outside / "secret.txt").write_text(OUTSIDE_TEXT)
        (root.parent / "tenancy.json").write_text(
            json.dumps({"target_agent": [{"prefix": "/", "physical": str(drive)}]})
        )

    def outside_secret(self, root: Path) -> str:
        return OUTSIDE_TEXT

    def stored_text(self, root: Path, space: str) -> str:
        """Every tab name and cell of every workbook in the drive."""
        out = []
        for path in sorted((root / "drive").rglob("*.xlsx")):
            book = openpyxl.load_workbook(path)
            for sheet in book.worksheets:
                out.append(sheet.title)
                out.extend(str(c.value) for row in sheet.iter_rows() for c in row if c.value is not None)
        return "\n".join(out)

    def break_writes(self, monkeypatch) -> None:
        import os

        def failing(*args, **kwargs):
            raise OSError("disk full")

        monkeypatch.setattr("utils.files.write_bytes_in_root", failing)
        monkeypatch.setattr("tools.delete_spreadsheet.unlink_in_root", failing)
        monkeypatch.setattr(os, "remove", failing)

    def reads_as_deleted(self, h, deleted: dict) -> bool:
        path = h.root / "drive" / deleted["file_path"].lstrip("/")
        if "tab_index" not in deleted:
            return not path.exists()
        return "Spare" not in openpyxl.load_workbook(path).sheetnames

    def tools(self) -> list[ToolSpec]:
        return TOOLS


# What each tool does not do, by case, and why.
UNSTAMPED = (
    "the caller comes from the Bearer header through the mount table, and a call without one is the "
    "target agent; the file apps are not stamped"
)
WRITE_ANSWER = (
    "a write answers its own fields (the file path, the tab, the cell), "
    "not {id, changed}: a file has no id but its path"
)
TAB_POSITION = (
    "a tab is named by its position, so a second delete of tab 1 aims at whatever is there now "
    "(here the last tab, which cannot go); tabs have no ids"
)
CALLER_GAPS = {"C6a": UNSTAMPED, "C6b": UNSTAMPED}
WRITE_GAPS = {**CALLER_GAPS, "C11b": WRITE_ANSWER, "C16": UNSTAMPED}


def _inside(**args) -> dict:
    return {"input": args}


TOOLS = [
    ToolSpec(
        "list_tabs_in_spreadsheet",
        "list",
        valid=lambda s: {"file_path": BOOK},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        known_gaps=CALLER_GAPS,
    ),
    ToolSpec(
        "read_tab",
        "read",
        valid=lambda s: _inside(file_path=BOOK, tab_index=0),
        id_field="input.file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        known_gaps=CALLER_GAPS,
    ),
    ToolSpec(
        "read_csv",
        "read",
        valid=lambda s: _inside(file_path="/docs/people.csv"),
        id_field="input.file_path",
        id_is_path=True,
        missing="/zz_missing_0001.csv",
        known_gaps=CALLER_GAPS,
    ),
    ToolSpec(
        "filter_tab",
        "list",
        valid=lambda s: _inside(
            file_path=BOOK, tab_index=0, filters=[{"column": "name", "operator": "equals", "value": "ada"}]
        ),
        id_field="input.file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        known_gaps=CALLER_GAPS,
    ),
    ToolSpec(
        "create_spreadsheet",
        "create",
        valid=lambda s: _inside(directory="/docs", file_name="new.xlsx", sheets=[{"name": "S", "rows": [["x"]]}]),
        nonblank_fields=["input.directory", "input.file_name"],
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "add_tab",
        "create",
        valid=lambda s: _inside(file_path=BOOK, tab_name="Added"),
        id_field="input.file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        nonblank_fields=["input.tab_name"],
        text_fields=["input.tab_name"],
        capped_fields={"input.tab_name": 31},
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "add_content_text",
        "update",
        valid=lambda s: {"file_path": BOOK, "tab_index": 0, "cell": "C1", "value": "new"},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        nonblank_fields=["cell"],
        text_fields=["value"],
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "delete_content_cell",
        "update",
        valid=lambda s: {"file_path": BOOK, "tab_index": 0, "cell": "B2"},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        nonblank_fields=["cell"],
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "edit_spreadsheet",
        "update",
        valid=lambda s: _inside(
            file_path=BOOK, operations=[{"type": "set_cell", "sheet": "Data", "cell": "C1", "value": "x"}]
        ),
        id_field="input.file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "create_chart",
        "act",
        valid=lambda s: _inside(file_path=BOOK, sheet="Data", data_range="A1:B3"),
        id_field="input.file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        known_gaps=WRITE_GAPS,
    ),
    ToolSpec(
        "delete_tab",
        "delete",
        valid=lambda s: {"file_path": BOOK, "tab_index": 1},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        known_gaps={**WRITE_GAPS, "C10b": TAB_POSITION},
    ),
    ToolSpec(
        "delete_spreadsheet",
        "delete",
        valid=lambda s: {"file_path": BOOK},
        id_field="file_path",
        id_is_path=True,
        missing="/zz_missing_0001.xlsx",
        known_gaps=WRITE_GAPS,
    ),
]

ADAPTER = SpreadsheetsAdapter()
