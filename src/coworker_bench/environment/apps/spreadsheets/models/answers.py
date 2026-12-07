"""What each spreadsheets tool answers, and the text shown to the agent.

A cell value keeps the type openpyxl holds as JSON: dates and times as ISO text, other non-JSON values as text.
"""

import csv
import re
from datetime import date, time
from io import StringIO
from typing import Annotated, Any

from openpyxl.utils import column_index_from_string, get_column_letter
from pydantic import BaseModel, Field, PlainSerializer, RootModel


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value)


CellValue = Annotated[Any, PlainSerializer(_json_value, when_used="json")]


def _format_table_output(
    num_cols: int,
    values: list[list[Any]],
    headers: list[str] | None = None,
    formulas: dict[str, str] | None = None,
    compact: bool = False,
) -> str:
    """A table with column letters, an optional "H" row of headers, and numbered rows; or CSV when `compact`.

    A cell with a formula reads "value (formula)", or "(formula)" when it has no value.
    """
    if compact:
        output = StringIO()
        writer = csv.writer(output)
        if headers:
            writer.writerow([str(h) if h is not None else "" for h in headers])
        for row in values:
            writer.writerow([str(cell) if cell is not None else "" for cell in row])
        return output.getvalue().rstrip("\r\n")

    lines = ["\t" + "\t".join(get_column_letter(i + 1) for i in range(num_cols))]

    start_row = 1
    if headers:
        row_data = ["H"]
        for col_idx in range(num_cols):
            if col_idx < len(headers):
                row_data.append(str(headers[col_idx]) if headers[col_idx] is not None else "")
            else:
                row_data.append("")
        lines.append("\t".join(row_data))
        start_row = 2

    for row_idx, row in enumerate(values):
        actual_row_num = start_row + row_idx
        row_data = [str(actual_row_num)]
        for col_idx in range(num_cols):
            if col_idx < len(row):
                cell_value = row[col_idx]
                cell_ref = f"{get_column_letter(col_idx + 1)}{actual_row_num}"
                if formulas and cell_ref in formulas:
                    formula = formulas[cell_ref]
                    if cell_value is None or cell_value == "":
                        cell_str = f"({formula})"
                    else:
                        cell_str = f"{cell_value} ({formula})"
                else:
                    cell_str = str(cell_value) if cell_value is not None else ""
            else:
                cell_str = ""
            row_data.append(cell_str)
        lines.append("\t".join(row_data))

    return "\n".join(lines)


class CellRead(BaseModel):
    cell: str  # the cell read, in uppercase
    value: CellValue
    formula: str | None = None  # the cell's formula, when formulas were asked for and it has one
    compact: bool = Field(default=False, exclude=True)  # how the text is laid out


class RangeRead(BaseModel):
    range: str  # the range read, in uppercase, or "all" for the whole tab
    values: list[list[CellValue]]  # rows of cells
    formulas: dict[str, str] | None = None  # cell reference to formula, when formulas were asked for and any exist
    truncated: bool = False  # the read stopped at max_rows or max_cols
    rows_returned: int | None = None
    cols_returned: int | None = None
    warning: str | None = None
    compact: bool = Field(default=False, exclude=True)


class TabRead(RootModel[CellRead | RangeRead]):
    """One cell, or a range of them."""


def cell_read_text(read: CellRead) -> str:
    if read.compact:
        return str(read.value) if read.value is not None else ""
    base = f"{{'cell': '{read.cell}', 'value': {read.value!r}"
    if read.formula is not None:
        base += f", 'formula': {read.formula!r}"
    return base + "}"


def range_read_text(read: RangeRead) -> str:
    if not read.values:
        return "" if read.compact else f"Range: {read.range}\nTable: (empty)"

    if read.compact:
        output = StringIO()
        writer = csv.writer(output)
        for row in read.values:
            writer.writerow([str(cell) if cell is not None else "" for cell in row])
        return output.getvalue().rstrip("\r\n")

    num_cols = max(len(row) for row in read.values)
    start_col_idx = 1
    start_row_idx = 1
    if read.range != "all":
        match = re.match(r"([A-Z]+)(\d+)", read.range.split(":")[0])
        if match:
            start_col_idx = column_index_from_string(match.group(1))
            start_row_idx = int(match.group(2))

    lines = ["\t" + "\t".join(get_column_letter(start_col_idx + i) for i in range(num_cols))]
    for row_idx, row in enumerate(read.values):
        actual_row_num = start_row_idx + row_idx
        row_data = [str(actual_row_num)]
        for col_idx in range(num_cols):
            if col_idx < len(row):
                cell_value = row[col_idx]
                cell_ref = f"{get_column_letter(start_col_idx + col_idx)}{actual_row_num}"
                if read.formulas and cell_ref in read.formulas:
                    formula = read.formulas[cell_ref]
                    if cell_value is None or cell_value == "":
                        cell_str = f"({formula})"
                    else:
                        cell_str = f"{cell_value} ({formula})"
                else:
                    cell_str = str(cell_value) if cell_value is not None else ""
            else:
                cell_str = ""
            row_data.append(cell_str)
        lines.append("\t".join(row_data))
    table = "\n".join(lines)

    result = f"Range: {read.range}\n"
    if read.warning:
        result += f"\n⚠️  {read.warning}\n\n"
    if read.truncated:
        result += (
            f"\n⚠️  Output truncated to {read.rows_returned} rows, {read.cols_returned} cols."
            f" Sheet may contain more data.\n"
            f"   To see all data, use: max_rows=None, max_cols=None\n"
            f"   Note: This may produce very large output and use excessive tokens.\n\n"
        )
    return result + f"Table:\n{table}"


def tab_read_text(read: TabRead) -> str:
    inner = read.root
    return cell_read_text(inner) if isinstance(inner, CellRead) else range_read_text(inner)


class TabInfo(BaseModel):
    name: str
    index: int  # 0-based; the tab_index other tools take
    row_count: int
    column_count: int


class TabList(BaseModel):
    worksheets: list[TabInfo]


def tab_list_text(tabs: TabList) -> str:
    worksheets = ", ".join(
        f"{{'name': '{ws.name}', 'index': {ws.index}, 'row_count': {ws.row_count}, 'column_count': {ws.column_count}}}"
        for ws in tabs.worksheets
    )
    return f"{{'worksheets': [{worksheets}]}}"


class CsvRead(BaseModel):
    file_path: str
    headers: list[str] | None = None  # the first row, when it is a header row
    values: list[list[CellValue]]  # data rows: empty cells are null, numbers are numbers
    row_count: int
    column_count: int
    truncated: bool = False  # the read stopped at row_limit
    rows_returned: int | None = None
    compact: bool = Field(default=False, exclude=True)


def csv_read_text(read: CsvRead) -> str:
    if not read.values and not read.headers:
        return "" if read.compact else f"File: {read.file_path}\nTable: (empty)"

    table = _format_table_output(
        num_cols=read.column_count, values=read.values, headers=read.headers, compact=read.compact
    )
    if read.compact:
        return table

    result = f"File: {read.file_path}\n"
    if read.truncated:
        result += (
            f"\n⚠️  Output truncated to {read.rows_returned} rows."
            f" File may contain more data.\n"
            f"   To see all data, use: row_limit=None\n"
            f"   Note: This may produce very large output and use excessive tokens.\n\n"
        )
    return result + f"Rows: {read.row_count}, Columns: {read.column_count}\nTable:\n{table}"


class TabFiltered(BaseModel):
    range: str  # the range filtered, in uppercase, or "all"
    filters_applied: int
    rows_matched: int
    total_rows: int  # data rows looked at, without the header row
    values: list[list[CellValue]]  # the rows that matched
    headers: list[str] | None = None
    formulas: dict[str, str] | None = None
    diagnostic: str | None = None  # why nothing matched, when asked
    compact: bool = Field(default=False, exclude=True)


def tab_filtered_text(result: TabFiltered) -> str:
    summary = (
        f"Range: {result.range}\n"
        f"Filters applied: {result.filters_applied}\n"
        f"Rows matched: {result.rows_matched}/{result.total_rows}\n"
    )
    if not result.values:
        if result.compact:
            return ""
        base = summary + "Table: (no matching rows)"
        if result.diagnostic:
            base += f"\n\n{result.diagnostic}"
        return base

    num_cols = max(len(row) for row in result.values)
    if result.headers:
        num_cols = max(num_cols, len(result.headers))
    table = _format_table_output(
        num_cols=num_cols,
        values=result.values,
        headers=result.headers,
        formulas=result.formulas,
        compact=result.compact,
    )
    return table if result.compact else summary + f"Table:\n{table}"


class SpreadsheetCreated(BaseModel):
    file_name: str
    file_path: str
    sheets_created: int


class SpreadsheetDeleted(BaseModel):
    file_path: str


class SpreadsheetEdited(BaseModel):
    file_path: str
    operations_applied: int


class TabAdded(BaseModel):
    tab_name: str
    file_path: str
    rows_added: int | None = None  # rows written, the header row included; null when no data was given


class TabDeleted(BaseModel):
    tab_name: str
    tab_index: int
    file_path: str


class CellAdded(BaseModel):
    cell: str
    tab_index: int
    file_path: str


class CellCleared(BaseModel):
    cell: str
    tab_index: int
    file_path: str
    old_value: CellValue = None  # what the cell held; null when it was empty


class ChartCreated(BaseModel):
    file_path: str
    sheet: str
    chart_type: str
    title: str | None = None
    position: str  # the chart's top-left cell, in uppercase
