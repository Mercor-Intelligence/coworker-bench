from io import BytesIO
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from models.answers import CellCleared
from openpyxl import load_workbook
from pydantic import Field
from utils.cells import check_cell
from utils.files import STALE_TABS, read_file, save_workbook, tabs_moved
from utils.refusals import check_file_path, check_tab_index, existing_file, failed, refusing_failures, tab_out_of_range


@kit_tool(data=CellCleared)
def delete_content_cell(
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
            description="Excel cell reference to clear (e.g., 'A1', 'B5'). Case-insensitive. Sets cell value to null/empty"
        ),
    ],
) -> CellCleared:
    """Clear the content of a specific cell, setting it to empty."""
    with refusing_failures():
        return _delete_content(file_path, tab_index, cell)


def _delete_content(file_path: str, tab_index: int, cell: str) -> CellCleared:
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
            cell_obj = worksheet[cell]
            old_value = cell_obj.value
            cell_obj.value = None
        except Exception as exc:
            raise Refusal("invalid_input", f"Invalid cell reference '{cell}': {exc!r}", field="cell") from exc

        save_workbook(workbook, target_path)
        return CellCleared(cell=cell, tab_index=tab_index, file_path=file_path, old_value=old_value)
    except Refusal:
        raise
    except Exception as exc:
        raise failed("Failed to delete cell content", exc) from exc
    finally:
        if workbook is not None:
            workbook.close()
