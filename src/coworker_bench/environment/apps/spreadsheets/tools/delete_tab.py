from io import BytesIO
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from models.answers import TabDeleted
from openpyxl import load_workbook
from pydantic import Field
from utils.files import STALE_TABS, read_file, save_workbook, tabs_moved
from utils.refusals import check_file_path, check_tab_index, existing_file, failed, refusing_failures, tab_out_of_range


@kit_tool(data=TabDeleted)
def delete_tab(
    file_path: Annotated[
        str,
        Field(description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx')"),
    ],
    tab_index: Annotated[
        int,
        Field(
            description="0-based index of the worksheet tab to delete (e.g., 0 for first tab). Cannot delete the last remaining tab in a workbook",
            ge=0,
        ),
    ],
) -> TabDeleted:
    """Remove a worksheet tab from a workbook."""
    with refusing_failures():
        return _delete_tab(file_path, tab_index)


def _delete_tab(file_path: str, tab_index: int) -> TabDeleted:
    check_file_path(file_path)
    check_tab_index(tab_index)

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

        if len(workbook.sheetnames) == 1:
            raise Refusal(
                "wrong_state",
                "Cannot delete the only remaining tab. Excel requires at least one worksheet.",
                field="tab_index",
            )

        if tab_index >= len(workbook.sheetnames):
            raise tab_out_of_range(tab_index, len(workbook.sheetnames))

        sheet_to_delete = workbook.sheetnames[tab_index]
        workbook.remove(workbook[sheet_to_delete])

        save_workbook(workbook, target_path)
        return TabDeleted(tab_name=sheet_to_delete, tab_index=tab_index, file_path=file_path)
    except Refusal:
        raise
    except Exception as exc:
        raise failed("Failed to delete tab", exc) from exc
    finally:
        if workbook is not None:
            workbook.close()
