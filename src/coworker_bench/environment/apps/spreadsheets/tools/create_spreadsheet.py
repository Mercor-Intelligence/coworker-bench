import os

from app_kit.tool import Refusal, kit_tool
from mcp_schema import FlatBaseModel
from models.answers import SpreadsheetCreated
from models.sheet import SheetDefinition
from openpyxl import Workbook
from pydantic import Field
from utils.files import save_workbook
from utils.helpers import clashing_tab, tab_name_error
from utils.path_utils import PathTraversalError, makedirs_in_root, resolve_new_file_path
from utils.refusals import failed, refusing_failures


class CreateSpreadsheetInput(FlatBaseModel):
    directory: str = Field(
        ...,
        description="Absolute directory path where the spreadsheet will be created. Use '/' for root or a nested path (e.g., '/reports/2024', '/data')",
    )
    file_name: str = Field(
        ...,
        description="Output filename ending with .xlsx (e.g., 'sales_report.xlsx', 'inventory.xlsx'). Must not contain '/' characters",
    )
    sheets: list[SheetDefinition] = Field(
        ...,
        description=(
            "List of sheet definitions. Each sheet has: "
            "'name' (required, string) - the tab name (e.g., 'Sheet1', 'Sales Data'); "
            "'headers' (optional, list) - column headers as strings/numbers, freezes first row if provided (e.g., ['Name', 'Age', 'City']); "
            "'rows' (optional, list of lists) - 2D array of cell values where each inner list is a row (e.g., [['John', 30, 'NYC'], ['Jane', 25, 'LA']]). "
            "When headers are provided, each row must have the same number of elements as headers."
        ),
    )


@kit_tool(data=SpreadsheetCreated)
def create_spreadsheet(input: CreateSpreadsheetInput) -> SpreadsheetCreated:
    """Create a new .xlsx workbook with one or more tabs, each with optional headers and rows."""
    with refusing_failures():
        return _create(input)


def _create(input: CreateSpreadsheetInput) -> SpreadsheetCreated:
    directory = input.directory
    file_name = input.file_name
    sheets = input.sheets

    if not isinstance(directory, str) or not directory:
        raise Refusal("invalid_input", "Directory is required", field="input.directory")
    if not directory.startswith("/"):
        raise Refusal("invalid_input", "Directory must start with /", field="input.directory")

    if not isinstance(file_name, str) or not file_name:
        raise Refusal("invalid_input", "File name is required", field="input.file_name")
    if "/" in file_name:
        raise Refusal("invalid_input", "File name cannot contain /", field="input.file_name")
    if not file_name.lower().endswith(".xlsx"):
        raise Refusal("invalid_input", "File name must end with .xlsx", field="input.file_name")

    if not isinstance(sheets, list) or not sheets:
        raise Refusal("invalid_input", "Sheets must be a non-empty list", field="input.sheets")

    sheet_models: list[SheetDefinition] = []
    seen_sheet_names: list[str] = []
    for sheet_model in sheets:
        if name_error := tab_name_error(sheet_model.name):
            raise Refusal("invalid_input", f"Sheet '{sheet_model.name}': {name_error}", field="input.sheets")
        if (clash := clashing_tab(sheet_model.name, seen_sheet_names)) is not None:
            if clash == sheet_model.name:
                raise Refusal("invalid_input", f"Duplicate sheet name '{sheet_model.name}'", field="input.sheets")
            raise Refusal(
                "invalid_input",
                f"Duplicate sheet name '{sheet_model.name}': tab names are not case-sensitive and '{clash}' is already used",
                field="input.sheets",
            )
        seen_sheet_names.append(sheet_model.name)

        if sheet_model.headers is not None:
            header_length = len(sheet_model.headers)
            for row_index, row in enumerate(sheet_model.rows):
                if len(row) != header_length:
                    raise Refusal(
                        "invalid_input",
                        f"Row {row_index} in sheet '{sheet_model.name}' must match header length",
                        field="input.sheets",
                    )

        sheet_models.append(sheet_model)

    try:
        target_path = resolve_new_file_path(directory, file_name)
    except PathTraversalError:
        raise Refusal("not_found", f"Invalid path: {directory}/{file_name}", field="input.directory") from None
    except ValueError as exc:
        raise Refusal("invalid_input", str(exc), field="input.file_name") from None

    storage_folder = "" if directory == "/" else directory.rstrip("/")
    storage_path = f"{storage_folder}/{file_name}"
    if os.path.exists(target_path):
        raise Refusal(
            "conflict",
            f"File already exists: {storage_path}. Choose another name, or edit the existing file.",
            field="input.file_name",
        )

    try:
        makedirs_in_root(os.path.dirname(target_path))
    except NotADirectoryError as exc:
        # A name on the way is a file (mcp_tenancy's message names it).
        raise Refusal("invalid_input", f"Cannot make the folder {directory}: {exc}.", field="input.directory") from None

    workbook = Workbook()
    first_sheet = sheet_models[0]
    ws = workbook.active

    if not ws:
        raise Refusal("internal", "Failed to create workbook")

    ws.title = first_sheet.name

    if first_sheet.headers:
        ws.append(first_sheet.headers)
        ws.freeze_panes = "A2"
    for row in first_sheet.rows:
        ws.append(row)

    for sheet_model in sheet_models[1:]:
        ws = workbook.create_sheet(title=sheet_model.name)
        if sheet_model.headers:
            ws.append(sheet_model.headers)
            ws.freeze_panes = "A2"
        for row in sheet_model.rows:
            ws.append(row)

    try:
        save_workbook(workbook, target_path)
    except Exception as exc:
        raise failed("Failed to create sheet", exc) from exc
    finally:
        workbook.close()

    return SpreadsheetCreated(file_name=file_name, file_path=storage_path, sheets_created=len(sheet_models))
