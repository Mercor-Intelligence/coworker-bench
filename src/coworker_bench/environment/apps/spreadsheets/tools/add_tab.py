from io import BytesIO

from app_kit.tool import Refusal, kit_tool
from mcp_schema import FlatBaseModel
from models.answers import TabAdded
from models.sheet import SheetData
from openpyxl import load_workbook
from pydantic import Field
from utils.files import read_file, save_workbook
from utils.helpers import clashing_tab, tab_name_error
from utils.refusals import check_file_path, existing_file, failed, refusing_failures


class AddTabInput(FlatBaseModel):
    file_path: str = Field(
        ...,
        description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx'). File must exist",
    )
    tab_name: str = Field(
        ...,
        description="Name for the new worksheet tab (e.g., 'Sheet2', 'Sales Data'). Maximum 31 characters. Cannot contain: \\ / ? * [ ]. Must not already exist in workbook",
        max_length=31,
    )
    sheet_data: SheetData | None = Field(
        None,
        description="Initial data with 'headers' (list of column names) and 'rows' (list of lists of cell values). If headers are provided, rows must match header length. Headers freeze the first row automatically",
    )


@kit_tool(data=TabAdded)
def add_tab(input: AddTabInput) -> TabAdded:
    """Add a new tab to an existing workbook, optionally filled with headers and rows."""
    with refusing_failures():
        return _add_tab(input)


def _add_tab(input: AddTabInput) -> TabAdded:
    file_path = input.file_path
    tab_name = input.tab_name
    sheet_data = input.sheet_data

    check_file_path(file_path, at="input.")

    if not isinstance(tab_name, str) or not tab_name.strip():
        raise Refusal("invalid_input", "Tab name is required", field="input.tab_name")

    if name_error := tab_name_error(tab_name):
        raise Refusal("invalid_input", name_error, field="input.tab_name")

    sheet_model = None
    if sheet_data is not None:
        sheet_model = sheet_data

        if sheet_model.headers is not None:
            header_length = len(sheet_model.headers)
            for row_index, row in enumerate(sheet_model.rows):
                if len(row) != header_length:
                    raise Refusal(
                        "invalid_input",
                        f"Row {row_index} must match header length ({header_length})",
                        field="input.sheet_data",
                    )

    target_path = existing_file(file_path, at="input.")
    try:
        file_bytes = read_file(target_path)
    except Exception as exc:
        raise failed("Failed to read spreadsheet", exc) from exc

    workbook = None
    try:
        workbook = load_workbook(BytesIO(file_bytes))

        if (clash := clashing_tab(tab_name, workbook.sheetnames)) is not None:
            existing_tabs = ", ".join(workbook.sheetnames)
            if clash == tab_name:
                raise Refusal(
                    "conflict",
                    f"Tab '{tab_name}' already exists. Existing tabs: {existing_tabs}",
                    field="input.tab_name",
                )
            raise Refusal(
                "conflict",
                f"Tab '{tab_name}' already exists as '{clash}' (tab names are not case-sensitive). "
                f"Existing tabs: {existing_tabs}",
                field="input.tab_name",
            )

        ws = workbook.create_sheet(title=tab_name)

        if sheet_model and sheet_model.headers is not None:
            ws.append(sheet_model.headers)
            ws.freeze_panes = "A2"

        if sheet_model and sheet_model.rows:
            for row in sheet_model.rows:
                ws.append(row)

        save_workbook(workbook, target_path)

        rows_added = None
        if sheet_model and (sheet_model.headers is not None or sheet_model.rows):
            row_count = len(sheet_model.rows)
            if sheet_model.headers is not None:
                row_count += 1  # Count the header row
            rows_added = row_count

        return TabAdded(tab_name=tab_name, file_path=file_path, rows_added=rows_added)
    except Refusal:
        raise
    except Exception as exc:
        raise failed("Failed to add tab", exc) from exc
    finally:
        if workbook is not None:
            workbook.close()
