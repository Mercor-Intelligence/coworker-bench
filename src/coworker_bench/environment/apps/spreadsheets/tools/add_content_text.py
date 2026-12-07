from io import BytesIO
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from models.answers import CellAdded
from openpyxl import load_workbook
from pydantic import Field
from utils.cells import check_cell
from utils.files import STALE_TABS, read_file, save_workbook, tabs_moved
from utils.new_functions import natural_formula
from utils.refusals import check_file_path, check_tab_index, existing_file, failed, refusing_failures, tab_out_of_range


@kit_tool(data=CellAdded)
def add_content_text(
    file_path: Annotated[
        str,
        Field(description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx')"),
    ],
    tab_index: Annotated[
        int,
        Field(
            description="0-based worksheet tab index (e.g., 0 for first tab, 1 for second tab)",
            ge=0,
        ),
    ],
    cell: Annotated[
        str,
        Field(
            description="Excel cell reference (e.g., 'A1', 'B5'). Case-insensitive. The cell must be empty; this tool will not overwrite existing values"
        ),
    ],
    value: Annotated[
        str | int | float | bool,
        Field(
            description="Value to set in the cell. Can be string, number, boolean, or formula starting with '='",
            json_schema_extra={"type": "string"},
        ),
    ],
) -> CellAdded:
    """Add text, number, or formula to a specific cell in a worksheet.

    The target cell must be empty; this tool will not overwrite existing values.
    """
    with refusing_failures():
        return _add_content(file_path, tab_index, cell, value)


def _add_content(file_path: str, tab_index: int, cell: str, value: str | int | float | bool) -> CellAdded:
    check_file_path(file_path)
    check_tab_index(tab_index)
    cell = check_cell(cell)

    target_path = existing_file(file_path)
    try:
        file_bytes = read_file(target_path)
    except Exception as exc:
        raise failed("Failed to read spreadsheet", exc) from exc

    workbook = None
    try:
        workbook = load_workbook(BytesIO(file_bytes))

        if tabs_moved(target_path, workbook):
            raise Refusal("conflict", STALE_TABS, field="tab_index")

        if tab_index >= len(workbook.sheetnames):
            raise tab_out_of_range(tab_index, len(workbook.sheetnames))

        worksheet = workbook[workbook.sheetnames[tab_index]]

        try:
            current_value = worksheet[cell].value
        except Exception as exc:
            raise Refusal("invalid_input", f"Invalid cell reference '{cell}': {exc!r}", field="cell") from exc
        if current_value is not None:
            shown = natural_formula(current_value) if isinstance(current_value, str) else current_value
            raise Refusal(
                "wrong_state", f"Cell {cell} already contains a value: {shown!r}. Cannot overwrite.", field="cell"
            )

        worksheet[cell] = value

        save_workbook(workbook, target_path)
        return CellAdded(cell=cell, tab_index=tab_index, file_path=file_path)
    except Refusal:
        raise
    except Exception as exc:
        raise failed("Failed to add content", exc) from exc
    finally:
        if workbook is not None:
            workbook.close()
