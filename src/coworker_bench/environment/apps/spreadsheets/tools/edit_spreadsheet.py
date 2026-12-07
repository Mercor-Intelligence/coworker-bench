import os
from io import BytesIO
from typing import TYPE_CHECKING, Any, cast

from app_kit.tool import Refusal, kit_tool
from mcp_schema import FlatBaseModel
from models.answers import SpreadsheetEdited
from models.sheet import (
    AddConditionalFormattingOperation,
    AddDataValidationOperation,
    AddImageOperation,
    AddNamedRangeOperation,
    AppendRowsOperation,
    DeleteNamedRangeOperation,
    FormatCellsOperation,
    FreezePanesOperation,
    MergeCellsOperation,
    RenameSheetOperation,
    SetAutoFilterOperation,
    SetCellOperation,
    SetColumnWidthOperation,
    SetNumberFormatOperation,
    SetRowHeightOperation,
    SheetUpdateOperation,
    UnmergeCellsOperation,
)
from openpyxl import load_workbook
from openpyxl.drawing.image import Image
from openpyxl.formatting.rule import (
    CellIsRule,
    ColorScaleRule,
    DataBarRule,
    FormulaRule,
    Rule,
)
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.styles.differential import DifferentialStyle
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from pydantic import Field
from utils.files import read_file, save_workbook
from utils.helpers import MAX_TAB_NAME_LENGTH, clashing_tab, tab_name_error
from utils.path_utils import PathTraversalError, resolve_under_root
from utils.refusals import check_file_path, existing_file, failed, refusing_failures

if TYPE_CHECKING:
    from openpyxl.styles.borders import _SideStyle
    from openpyxl.styles.fills import _FillsType


def _parse_hex_color(value: str | None) -> str | None:
    """Parse hex color string to openpyxl format (AARRGGBB)."""
    if value is None:
        return None
    s = value.strip().lstrip("#").upper()
    if len(s) == 6:
        return f"FF{s}"
    elif len(s) == 8:
        return s
    raise ValueError(f"Invalid color format: {value}. Use 6 or 8 hex digits.")


def _parse_range_with_worksheet(cell_range: str, worksheet: Any) -> tuple[int, int, int, int]:
    """Parse a range string into (min_col, min_row, max_col, max_row); column and row ranges use the worksheet dimensions."""
    import re

    from openpyxl.utils import column_index_from_string, range_boundaries

    col_range_match = re.match(r"^([A-Za-z]+):([A-Za-z]+)$", cell_range)
    if col_range_match:
        col1 = column_index_from_string(col_range_match.group(1).upper())
        col2 = column_index_from_string(col_range_match.group(2).upper())
        min_col = min(col1, col2)
        max_col = max(col1, col2)
        min_row = 1
        max_row = max(worksheet.max_row or 1, 1)
        return min_col, min_row, max_col, max_row

    row_range_match = re.match(r"^([1-9][0-9]*):([1-9][0-9]*)$", cell_range)
    if row_range_match:
        row1 = int(row_range_match.group(1))
        row2 = int(row_range_match.group(2))
        min_row = min(row1, row2)
        max_row = max(row1, row2)
        min_col = 1
        max_col = max(worksheet.max_column or 1, 1)
        return min_col, min_row, max_col, max_row

    try:
        min_col, min_row, max_col, max_row = range_boundaries(cell_range)
        return min_col, min_row, max_col, max_row
    except Exception as exc:
        raise ValueError(f"Invalid range '{cell_range}': {exc}") from exc


def _format_cell(cell: Any, operation: FormatCellsOperation) -> None:
    """Apply formatting properties to a single cell."""
    font_changed = any(
        [
            operation.font_name is not None,
            operation.font_size is not None,
            operation.font_bold is not None,
            operation.font_italic is not None,
            operation.font_underline is not None,
            operation.font_color is not None,
        ]
    )

    if font_changed:
        current_font = cell.font
        cell.font = Font(
            name=operation.font_name if operation.font_name is not None else current_font.name,
            size=operation.font_size if operation.font_size is not None else current_font.size,
            bold=operation.font_bold if operation.font_bold is not None else current_font.bold,
            italic=operation.font_italic if operation.font_italic is not None else current_font.italic,
            underline="single"
            if operation.font_underline
            else (None if operation.font_underline is False else current_font.underline),
            color=_parse_hex_color(operation.font_color) if operation.font_color is not None else current_font.color,
        )

    if operation.fill_color is not None or operation.fill_pattern is not None:
        fill_type = cast("_FillsType", operation.fill_pattern or "solid")
        fg_color = _parse_hex_color(operation.fill_color) if operation.fill_color else "FFFFFFFF"
        cell.fill = PatternFill(
            start_color=fg_color,
            end_color=fg_color,
            fill_type=fill_type,
        )

    alignment_changed = any(
        [
            operation.horizontal_alignment is not None,
            operation.vertical_alignment is not None,
            operation.wrap_text is not None,
        ]
    )

    if alignment_changed:
        current_align = cell.alignment
        cell.alignment = Alignment(
            horizontal=operation.horizontal_alignment
            if operation.horizontal_alignment is not None
            else current_align.horizontal,
            vertical=operation.vertical_alignment
            if operation.vertical_alignment is not None
            else current_align.vertical,
            wrap_text=operation.wrap_text if operation.wrap_text is not None else current_align.wrap_text,
        )

    if operation.border_style is not None or operation.border_color is not None:
        border_color = _parse_hex_color(operation.border_color) if operation.border_color else "FF000000"
        style = cast("_SideStyle", operation.border_style or "thin")
        side = Side(style=style, color=border_color)

        sides = operation.border_sides if operation.border_sides is not None else ["left", "right", "top", "bottom"]
        current_border = cell.border

        cell.border = Border(
            left=side if "left" in sides else current_border.left,
            right=side if "right" in sides else current_border.right,
            top=side if "top" in sides else current_border.top,
            bottom=side if "bottom" in sides else current_border.bottom,
        )


def _apply_formatting(worksheet: Any, operation: FormatCellsOperation) -> int:
    """Apply formatting to a cell range. Returns count of cells formatted."""
    cell_range = operation.range

    if ":" not in cell_range:
        cell = worksheet[cell_range]
        _format_cell(cell, operation)
        return 1

    min_col, min_row, max_col, max_row = _parse_range_with_worksheet(cell_range, worksheet)

    cell_count = 0
    for row in worksheet.iter_rows(min_row=min_row, max_row=max_row, min_col=min_col, max_col=max_col):
        for cell in row:
            _format_cell(cell, operation)
            cell_count += 1

    return cell_count


# Tab names are matched ignoring case, as Excel and openpyxl match them: "data" is the tab "Data".


def _tab(workbook, sheet_name: str):
    """The tab named `sheet_name` ignoring case, or a not_found refusal."""
    if (name := clashing_tab(sheet_name, workbook.sheetnames)) is None:
        raise Refusal(
            "not_found",
            f"Sheet '{sheet_name}' does not exist. Existing sheets: {', '.join(workbook.sheetnames)}",
            field="input.operations",
        )
    return workbook[name]


def _tab_or_new(workbook, sheet_name: str):
    """The tab named `sheet_name` ignoring case, or a new tab of that name."""
    if (name := clashing_tab(sheet_name, workbook.sheetnames)) is not None:
        return workbook[name]
    if (error := tab_name_error(sheet_name)) is not None:
        raise Refusal("invalid_input", error, field="input.operations")
    return workbook.create_sheet(title=sheet_name)


def _rename_tab(workbook, sheet_name: str, new_name: str) -> None:
    worksheet = _tab(workbook, sheet_name)
    if (error := tab_name_error(new_name)) is not None:
        raise Refusal("invalid_input", error, field="input.operations")
    others = [name for name in workbook.sheetnames if name != worksheet.title]
    if (clash := clashing_tab(new_name, others)) is not None:
        detail = "" if clash == new_name else f" as '{clash}' (tab names are not case-sensitive)"
        raise Refusal("conflict", f"Sheet '{new_name}' already exists{detail}", field="input.operations")
    if new_name != worksheet.title and new_name.lower() == worksheet.title.lower():
        # openpyxl counts the tab's own name as taken and would make "data" into "data1": step
        # through a name no tab has.
        worksheet.title = "_" * MAX_TAB_NAME_LENGTH
    worksheet.title = new_name


def _apply_number_format(worksheet: Any, operation: "SetNumberFormatOperation") -> int:
    """Apply number format to a cell range. Returns count of cells formatted."""
    cell_range = operation.range

    if ":" not in cell_range:
        cell = worksheet[cell_range]
        cell.number_format = operation.format
        return 1

    min_col, min_row, max_col, max_row = _parse_range_with_worksheet(cell_range, worksheet)

    cell_count = 0
    for row in worksheet.iter_rows(min_row=min_row, max_row=max_row, min_col=min_col, max_col=max_col):
        for cell in row:
            cell.number_format = operation.format
            cell_count += 1

    return cell_count


def _escape_text_for_formula(text: str) -> str:
    """Double the quotes, as Excel requires inside a formula string."""
    return text.replace('"', '""')


def _get_first_cell_from_range(cell_range: str) -> str:
    """The first cell of a range; a column range starts at row 1 and a row range at column A."""
    import re

    start = cell_range.split(":")[0]

    if re.match(r"^[A-Za-z]+[0-9]+$", start):
        return start

    if re.match(r"^[A-Za-z]+$", start):
        return f"{start}1"

    if re.match(r"^[0-9]+$", start):
        return f"A{start}"

    return start


def _convert_to_absolute_reference(cell_range: str) -> str:
    """Rewrite a cell or range with $ signs: "A1:B10" becomes "$A$1:$B$10"."""
    import re

    def make_cell_absolute(cell: str) -> str:
        """Convert a single cell reference to absolute."""
        match = re.match(r"^([A-Za-z]+)([0-9]+)$", cell)
        if match:
            col, row = match.groups()
            return f"${col.upper()}${row}"

        if re.match(r"^[A-Za-z]+$", cell):
            return f"${cell.upper()}"

        if re.match(r"^[0-9]+$", cell):
            return f"${cell}"

        return cell

    parts = cell_range.split(":")
    if len(parts) == 2:
        return f"{make_cell_absolute(parts[0])}:{make_cell_absolute(parts[1])}"
    else:
        return make_cell_absolute(parts[0])


def _create_conditional_formatting_rule(
    operation: "AddConditionalFormattingOperation",
) -> Rule:
    """Create a conditional formatting rule based on the operation parameters."""

    rule_type = operation.rule_type

    dxf = None
    if operation.fill_color or operation.font_color or operation.font_bold or operation.font_italic:
        font = None
        fill = None
        if operation.font_color or operation.font_bold or operation.font_italic:
            font = Font(
                color=_parse_hex_color(operation.font_color) if operation.font_color else None,
                bold=operation.font_bold,
                italic=operation.font_italic,
            )
        if operation.fill_color:
            fill_color = _parse_hex_color(operation.fill_color)
            fill = PatternFill(start_color=fill_color, end_color=fill_color, fill_type="solid")
        dxf = DifferentialStyle(font=font, fill=fill)

    if rule_type == "cellIs":
        # CellIsRule uses fill and font directly, not dxf
        font = None
        fill = None
        if operation.font_color or operation.font_bold or operation.font_italic:
            font = Font(
                color=_parse_hex_color(operation.font_color) if operation.font_color else None,
                bold=operation.font_bold,
                italic=operation.font_italic,
            )
        if operation.fill_color:
            fill_color = _parse_hex_color(operation.fill_color)
            fill = PatternFill(start_color=fill_color, end_color=fill_color, fill_type="solid")
        formulas = None
        if operation.formula:
            if operation.operator in ("between", "notBetween"):
                if not operation.formula2:
                    raise ValueError(
                        f"The '{operation.operator}' operator requires both formula and formula2 to specify the range boundaries"
                    )
                formulas = [operation.formula, operation.formula2]
            else:
                formulas = [operation.formula]
        return CellIsRule(
            operator=operation.operator,
            formula=formulas,
            stopIfTrue=True,
            font=font,
            fill=fill,
        )
    elif rule_type == "colorScale":
        colors = operation.color_scale_colors or ["FF0000", "FFFF00", "00FF00"]
        if len(colors) == 2:
            return ColorScaleRule(
                start_type="min",
                start_color=colors[0],
                end_type="max",
                end_color=colors[1],
            )
        else:
            return ColorScaleRule(
                start_type="min",
                start_color=colors[0],
                mid_type="percentile",
                mid_value=50,
                mid_color=colors[1],
                end_type="max",
                end_color=colors[2],
            )
    elif rule_type == "dataBar":
        bar_color = operation.data_bar_color or "638EC6"
        return DataBarRule(
            start_type="min",
            end_type="max",
            color=bar_color,
        )
    elif rule_type == "expression":
        # FormulaRule uses fill and font directly
        font = None
        fill = None
        if operation.font_color or operation.font_bold or operation.font_italic:
            font = Font(
                color=_parse_hex_color(operation.font_color) if operation.font_color else None,
                bold=operation.font_bold,
                italic=operation.font_italic,
            )
        if operation.fill_color:
            fill_color = _parse_hex_color(operation.fill_color)
            fill = PatternFill(start_color=fill_color, end_color=fill_color, fill_type="solid")
        return FormulaRule(
            formula=[operation.formula] if operation.formula else [],
            stopIfTrue=True,
            font=font,
            fill=fill,
        )
    elif rule_type == "top10":
        return Rule(
            type="top10",
            rank=operation.rank or 10,
            percent=operation.percent or False,
            dxf=dxf,
        )
    elif rule_type == "aboveAverage":
        return Rule(
            type="aboveAverage",
            aboveAverage=True,
            dxf=dxf,
        )
    elif rule_type == "duplicateValues":
        return Rule(
            type="duplicateValues",
            dxf=dxf,
        )
    elif rule_type == "uniqueValues":
        return Rule(
            type="uniqueValues",
            dxf=dxf,
        )
    elif rule_type == "containsText":
        return Rule(
            type="containsText",
            operator="containsText",
            text=operation.text,
            formula=[
                f'NOT(ISERROR(SEARCH("{_escape_text_for_formula(operation.text)}",{_get_first_cell_from_range(operation.range)})))'
            ]
            if operation.text
            else [],
            dxf=dxf,
        )
    elif rule_type == "notContainsText":
        return Rule(
            type="notContainsText",
            operator="notContains",
            text=operation.text,
            formula=[
                f'ISERROR(SEARCH("{_escape_text_for_formula(operation.text)}",{_get_first_cell_from_range(operation.range)}))'
            ]
            if operation.text
            else [],
            dxf=dxf,
        )
    elif rule_type == "beginsWith":
        escaped_text = _escape_text_for_formula(operation.text) if operation.text else ""
        return Rule(
            type="beginsWith",
            operator="beginsWith",
            text=operation.text,
            formula=[f'LEFT({_get_first_cell_from_range(operation.range)},LEN("{escaped_text}"))="{escaped_text}"']
            if operation.text
            else [],
            dxf=dxf,
        )
    elif rule_type == "endsWith":
        escaped_text = _escape_text_for_formula(operation.text) if operation.text else ""
        return Rule(
            type="endsWith",
            operator="endsWith",
            text=operation.text,
            formula=[f'RIGHT({_get_first_cell_from_range(operation.range)},LEN("{escaped_text}"))="{escaped_text}"']
            if operation.text
            else [],
            dxf=dxf,
        )
    elif rule_type == "containsBlanks":
        return Rule(
            type="containsBlanks",
            formula=[f"LEN(TRIM({_get_first_cell_from_range(operation.range)}))=0"],
            dxf=dxf,
        )
    elif rule_type == "notContainsBlanks":
        return Rule(
            type="notContainsBlanks",
            formula=[f"LEN(TRIM({_get_first_cell_from_range(operation.range)}))>0"],
            dxf=dxf,
        )
    else:
        raise ValueError(f"Unsupported rule type: {rule_type}")


def _append_rows(ws, rows: list[list[Any]], header_length: int | None) -> str | None:
    for index, row in enumerate(rows):
        if header_length is not None and len(row) != header_length:
            return f"Row {index} in sheet '{ws.title}' must match header length {header_length}"
        ws.append(row)
    return None


class EditSpreadsheetInput(FlatBaseModel):
    file_path: str = Field(
        ...,
        description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx')",
    )
    operations: list[SheetUpdateOperation] = Field(
        ...,
        description="List of edit operation objects. Each must include a 'type' field specifying the operation: 'set_cell', 'append_rows', 'rename_sheet', 'format_cells', 'merge_cells', 'unmerge_cells', 'set_column_width', 'set_row_height', 'freeze_panes', 'add_named_range', 'delete_named_range', 'add_data_validation', 'add_conditional_formatting', 'set_auto_filter', 'set_number_format', 'add_image'. Operations are applied in order",
    )


@kit_tool(data=SpreadsheetEdited)
def edit_spreadsheet(input: EditSpreadsheetInput) -> SpreadsheetEdited:
    """Make several edits to one workbook in order. If any edit fails, none is saved."""
    with refusing_failures():
        return _edit(input)


def _edit(input: EditSpreadsheetInput) -> SpreadsheetEdited:
    file_path = input.file_path
    operations = input.operations

    check_file_path(file_path, at="input.")

    if not isinstance(operations, list) or not operations:
        raise Refusal("invalid_input", "Operations must be a non-empty list", field="input.operations")

    target_path = existing_file(file_path, at="input.")
    try:
        file_bytes = read_file(target_path)
    except Exception as exc:
        raise failed("Failed to read spreadsheet", exc) from exc

    try:
        workbook = load_workbook(BytesIO(file_bytes))
    except Exception as exc:
        raise failed("Failed to open spreadsheet", exc, "invalid_input") from exc

    for operation in operations:
        if isinstance(operation, SetCellOperation):
            worksheet = _tab(workbook, operation.sheet)
            worksheet[operation.cell] = operation.value

        elif isinstance(operation, AppendRowsOperation):
            worksheet = _tab_or_new(workbook, operation.sheet)

            header_length = None
            if worksheet.max_row >= 1:
                first_row = next(worksheet.iter_rows(min_row=1, max_row=1, values_only=True))
                header_length = len([cell for cell in first_row if cell is not None])
                if header_length == 0:
                    header_length = None

            validation_error = _append_rows(worksheet, operation.rows, header_length)
            if validation_error:
                workbook.close()
                raise Refusal("invalid_input", validation_error, field="input.operations")

        elif isinstance(operation, RenameSheetOperation):
            _rename_tab(workbook, operation.sheet, operation.new_name)

        elif isinstance(operation, FormatCellsOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                _apply_formatting(worksheet, operation)
            except Exception as exc:
                workbook.close()
                raise failed("Failed to apply formatting", exc, "invalid_input") from exc

        elif isinstance(operation, MergeCellsOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                worksheet.merge_cells(operation.range)
            except Exception as exc:
                workbook.close()
                raise failed("Failed to merge cells", exc, "invalid_input") from exc

        elif isinstance(operation, UnmergeCellsOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                worksheet.unmerge_cells(operation.range)
            except Exception as exc:
                workbook.close()
                raise failed("Failed to unmerge cells", exc, "invalid_input") from exc

        elif isinstance(operation, SetColumnWidthOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                worksheet.column_dimensions[operation.column].width = operation.width
            except Exception as exc:
                workbook.close()
                raise failed("Failed to set column width", exc, "invalid_input") from exc

        elif isinstance(operation, SetRowHeightOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                worksheet.row_dimensions[operation.row].height = operation.height
            except Exception as exc:
                workbook.close()
                raise failed("Failed to set row height", exc, "invalid_input") from exc

        elif isinstance(operation, FreezePanesOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                worksheet.freeze_panes = operation.cell
            except Exception as exc:
                workbook.close()
                raise failed("Failed to freeze panes", exc, "invalid_input") from exc

        elif isinstance(operation, AddNamedRangeOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                if operation.name in workbook.defined_names:
                    workbook.close()
                    raise Refusal(
                        "conflict", f"Named range '{operation.name}' already exists", field="input.operations"
                    )
                # Escape single quotes in sheet name by doubling them (Excel requirement)
                escaped_sheet_name = worksheet.title.replace("'", "''")
                absolute_range = _convert_to_absolute_reference(operation.range)
                ref = f"'{escaped_sheet_name}'!{absolute_range}"
                defn = DefinedName(operation.name, attr_text=ref)
                workbook.defined_names.add(defn)
            except Refusal:
                raise
            except Exception as exc:
                workbook.close()
                raise failed("Failed to add named range", exc, "invalid_input") from exc

        elif isinstance(operation, DeleteNamedRangeOperation):
            try:
                if operation.name not in workbook.defined_names:
                    workbook.close()
                    raise Refusal(
                        "not_found", f"Named range '{operation.name}' does not exist", field="input.operations"
                    )
                del workbook.defined_names[operation.name]
            except Refusal:
                raise
            except Exception as exc:
                workbook.close()
                raise failed("Failed to delete named range", exc, "invalid_input") from exc

        elif isinstance(operation, AddDataValidationOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                dv = DataValidation(
                    type=operation.validation_type,
                    operator=operation.operator,
                    formula1=operation.formula1,
                    formula2=operation.formula2,
                    allow_blank=operation.allow_blank,
                    showErrorMessage=operation.show_error_message,
                    errorTitle=operation.error_title,
                    error=operation.error_message,
                    showInputMessage=operation.show_input_message,
                    promptTitle=operation.input_title,
                    prompt=operation.input_message,
                )
                dv.add(operation.range)
                worksheet.add_data_validation(dv)
            except Exception as exc:
                workbook.close()
                raise failed("Failed to add data validation", exc, "invalid_input") from exc

        elif isinstance(operation, AddConditionalFormattingOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                rule = _create_conditional_formatting_rule(operation)
                worksheet.conditional_formatting.add(operation.range, rule)
            except Exception as exc:
                workbook.close()
                raise failed("Failed to add conditional formatting", exc, "invalid_input") from exc

        elif isinstance(operation, SetAutoFilterOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                if operation.range is None:
                    worksheet.auto_filter.ref = None
                else:
                    worksheet.auto_filter.ref = operation.range
            except Exception as exc:
                workbook.close()
                raise failed("Failed to set auto filter", exc, "invalid_input") from exc

        elif isinstance(operation, SetNumberFormatOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                _apply_number_format(worksheet, operation)
            except Exception as exc:
                workbook.close()
                raise failed("Failed to set number format", exc, "invalid_input") from exc

        elif isinstance(operation, AddImageOperation):
            worksheet = _tab(workbook, operation.sheet)
            try:
                image_full_path = resolve_under_root(operation.image_path)
                if not os.path.exists(image_full_path):
                    workbook.close()
                    raise Refusal(
                        "not_found", f"Image file not found: {operation.image_path}", field="input.operations"
                    )
                img = Image(BytesIO(read_file(image_full_path)))
                if operation.width is not None:
                    img.width = operation.width
                if operation.height is not None:
                    img.height = operation.height
                worksheet.add_image(img, operation.cell)
            except Refusal:
                raise
            except PathTraversalError as exc:
                workbook.close()
                raise Refusal(
                    "not_found", f"Invalid image path: {operation.image_path}", field="input.operations"
                ) from exc
            except Exception as exc:
                workbook.close()
                raise failed("Failed to add image", exc, "invalid_input") from exc

    try:
        save_workbook(workbook, target_path)
    except Exception as exc:
        raise failed("Failed to save spreadsheet", exc) from exc
    finally:
        workbook.close()

    return SpreadsheetEdited(file_path=file_path, operations_applied=len(operations))
