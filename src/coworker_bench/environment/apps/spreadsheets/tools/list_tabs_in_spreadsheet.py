from io import BytesIO
from typing import Annotated

from app_kit.tool import kit_tool
from models.answers import TabInfo, TabList, tab_list_text
from openpyxl import load_workbook
from pydantic import Field
from utils.files import read_file, remember_tabs
from utils.refusals import check_file_path, existing_file, failed, refusing_failures


@kit_tool(data=TabList, render=tab_list_text)
def list_tabs_in_spreadsheet(
    file_path: Annotated[
        str,
        Field(description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx')"),
    ],
) -> TabList:
    """List the tabs in a workbook, with each tab's index, name, row count and column count."""
    with refusing_failures():
        return _list_tabs(file_path)


def _list_tabs(file_path: str) -> TabList:
    check_file_path(file_path)
    target_path = existing_file(file_path)

    try:
        workbook = load_workbook(BytesIO(read_file(target_path)))
        remember_tabs(target_path, workbook)
        worksheets = []
        for idx, sheet_name in enumerate(workbook.sheetnames):
            sheet = workbook[sheet_name]
            worksheets.append(
                TabInfo(
                    name=sheet_name,
                    index=idx,
                    row_count=sheet.max_row if sheet.max_row else 0,
                    column_count=sheet.max_column if sheet.max_column else 0,
                )
            )
        workbook.close()
        return TabList(worksheets=worksheets)
    except Exception as exc:
        raise failed("Failed to load workbook", exc, "invalid_input") from exc
