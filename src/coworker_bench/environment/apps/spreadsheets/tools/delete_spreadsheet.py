import os
from typing import Annotated

from app_kit.tool import Refusal, kit_tool
from mcp_tenancy import unlink_in_root
from models.answers import SpreadsheetDeleted
from pydantic import Field
from utils.refusals import check_file_path, failed, refusing_failures, resolved


@kit_tool(data=SpreadsheetDeleted)
def delete_spreadsheet(
    file_path: Annotated[
        str,
        Field(
            description="Absolute path to the .xlsx file to delete, starting with '/' (e.g., '/data/report.xlsx'). It cannot be undone"
        ),
    ],
) -> SpreadsheetDeleted:
    """Delete an Excel workbook file from the filesystem."""
    with refusing_failures():
        return _delete(file_path)


def _delete(file_path: str) -> SpreadsheetDeleted:
    check_file_path(file_path)
    target_path = resolved(file_path)

    try:
        if not os.path.exists(target_path):
            raise Refusal("not_found", f"File not found: {file_path}", field="file_path")
        if not os.path.isfile(target_path):
            raise Refusal("invalid_input", f"Not a file: {file_path}", field="file_path")
        unlink_in_root(target_path)
    except Refusal:
        raise
    except PermissionError:
        raise Refusal("forbidden", f"Permission denied: {file_path}", field="file_path") from None
    except Exception as exc:
        raise failed("Failed to delete spreadsheet", exc) from exc

    return SpreadsheetDeleted(file_path=file_path)
