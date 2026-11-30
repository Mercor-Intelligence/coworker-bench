from io import BytesIO

from app_kit.tool import Refusal, kit_tool
from loguru import logger
from mcp_schema import FlatBaseModel
from mcp_tenancy import stat_in_root
from models.answers import CellRead, RangeRead, TabRead, tab_read_text
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from pydantic import Field
from utils.files import read_file, remember_tabs
from utils.helpers import (
    normalize_cell_value,
    recalculated,
    trim_empty_trailing_data,
)
from utils.new_functions import natural_formula
from utils.refusals import check_file_path, check_tab_index, existing_file, failed, refusing_failures, tab_out_of_range

LARGE_FILE_WARNING_BYTES = 3 * 1024 * 1024 * 1024


def _try_recalculate_and_read(
    file_bytes: bytes,
    tab_index: int,
    max_rows: int | None,
    max_cols: int | None,
) -> list[list] | None:
    """Recalculate with LibreOffice on a temp copy and re-read the values; None when that is unavailable or yields nothing."""
    try:
        wb = load_workbook(BytesIO(recalculated(file_bytes)), read_only=True, data_only=True)
        try:
            ws = wb[wb.sheetnames[tab_index]]
            values: list[list] = []
            row_limit = max_rows if max_rows is not None else float("inf")
            for row_idx, row_cells in enumerate(ws.iter_rows(), start=1):
                if row_idx > row_limit:
                    break
                if max_cols is not None and len(row_cells) > max_cols:
                    row_cells = row_cells[:max_cols]
                row_values = [normalize_cell_value(c.value, c.number_format) for c in row_cells]
                values.append(row_values)
        finally:
            wb.close()

        values = trim_empty_trailing_data(values)
        return values if values else None
    except Exception as exc:
        logger.warning(f"LibreOffice recalculation fallback failed: {exc}")
        return None


def _read_formulas_as_values(
    file_bytes: bytes,
    tab_index: int,
    max_rows: int | None,
    max_cols: int | None,
) -> tuple[list[list], int]:
    """Read the sheet with formulas as the cell values; returns (values, formula_count)."""
    wb = load_workbook(BytesIO(file_bytes), read_only=True, data_only=False)
    try:
        ws = wb[wb.sheetnames[tab_index]]
        values: list[list] = []
        formula_count = 0
        row_limit = max_rows if max_rows is not None else float("inf")

        for row_idx, row_cells in enumerate(ws.iter_rows(), start=1):
            if row_idx > row_limit:
                break
            if max_cols is not None and len(row_cells) > max_cols:
                row_cells = row_cells[:max_cols]

            row_values = []
            for cell in row_cells:
                if isinstance(cell.value, str) and cell.value.startswith("="):
                    formula_count += 1
                    row_values.append(cell.value)
                else:
                    row_values.append(normalize_cell_value(cell.value, cell.number_format))
            values.append(row_values)
    finally:
        wb.close()

    return values, formula_count


class ReadTabInput(FlatBaseModel):
    file_path: str = Field(
        ...,
        description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx')",
    )
    tab_index: int = Field(
        ...,
        description="0-based worksheet tab index (e.g., 0 for first tab, 1 for second tab). Use list_tabs_in_spreadsheet to discover available tabs",
        ge=0,
    )
    cell_range: str | None = Field(
        None,
        description="Cell range to read. Single cell (e.g., 'A1', 'B5') returns one value; range (e.g., 'A1:C5', 'B2:D10') returns 2D array. If null/omitted, reads the entire worksheet",
    )
    include_formulas: bool = Field(
        False,
        description="Also return each cell's formula. Default: false.",
    )
    max_rows: int | None = Field(
        1000,
        description="Maximum rows to return (default 1000, None for unlimited)",
    )
    max_cols: int | None = Field(
        100,
        description="Maximum columns to return (default 100, None for unlimited)",
    )
    compact: bool = Field(
        False,
        description="Use compact CSV-style output without formatting (default False)",
    )


@kit_tool(data=TabRead, render=tab_read_text)
def read_tab(input: ReadTabInput) -> TabRead:
    """Read the values in a tab, or in part of it. Large tabs are cut off at max_rows and max_cols."""
    with refusing_failures():
        return TabRead(_as_written(_read_tab(input)))


def _as_written(read: CellRead | RangeRead) -> CellRead | RangeRead:
    """The read with each formula as Excel shows it, without the prefixes the file stores."""
    if isinstance(read, CellRead):
        if read.formula is not None:
            read.formula = natural_formula(read.formula)
        return read
    if read.formulas:
        read.formulas = {ref: natural_formula(f) for ref, f in read.formulas.items()}
    # Formula text stands in for values a workbook never had calculated.
    read.values = [
        [natural_formula(v) if isinstance(v, str) and v.startswith("=") else v for v in row] for row in read.values
    ]
    return read


def _read_tab(input: ReadTabInput) -> CellRead | RangeRead:
    file_path = input.file_path
    tab_index = input.tab_index
    cell_range = input.cell_range
    include_formulas = input.include_formulas
    max_rows = input.max_rows
    max_cols = input.max_cols
    compact = input.compact

    check_file_path(file_path, at="input.")
    check_tab_index(tab_index, at="input.")

    target_path = existing_file(file_path, at="input.")
    try:
        file_size = stat_in_root(target_path).st_size
        if file_size > LARGE_FILE_WARNING_BYTES:
            size_gb = file_size / (1024 * 1024 * 1024)
            logger.warning(
                f"Processing large file: {file_path} ({size_gb:.2f}GB). "
                "This may take longer and use significant memory."
            )
    except Exception as exc:
        raise failed("Failed to access file", exc) from exc

    try:
        file_bytes = read_file(target_path)
    except Exception as exc:
        raise failed("Failed to read file", exc) from exc

    try:
        if include_formulas:
            workbook_values = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
            try:
                workbook_formulas = load_workbook(BytesIO(file_bytes), read_only=True, data_only=False)
            except Exception as exc:
                workbook_values.close()
                raise failed("Failed to load workbook for formulas", exc, "invalid_input") from exc
        else:
            workbook_values = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
            workbook_formulas = None
    except Refusal:
        raise
    except Exception as exc:
        raise failed("Failed to load workbook", exc, "invalid_input") from exc

    remember_tabs(target_path, workbook_values)

    try:
        if tab_index >= len(workbook_values.sheetnames):
            sheet_count = len(workbook_values.sheetnames)
            workbook_values.close()
            if workbook_formulas:
                workbook_formulas.close()
            raise tab_out_of_range(tab_index, sheet_count, at="input.")

        worksheet_values = workbook_values[workbook_values.sheetnames[tab_index]]
        worksheet_formulas = workbook_formulas[workbook_formulas.sheetnames[tab_index]] if workbook_formulas else None

        if cell_range is None:
            values = []
            formulas_dict = {} if include_formulas else None

            row_limit = max_rows if max_rows is not None else float("inf")
            rows_truncated = False
            cols_truncated = False

            if include_formulas:
                for row_idx, row_cells in enumerate(worksheet_values.iter_rows(), start=1):
                    if row_idx > row_limit:
                        logger.info(f"Stopped at row {row_limit} (max_rows limit reached)")
                        rows_truncated = True
                        break

                    if max_cols is not None and len(row_cells) > max_cols:
                        row_values = [normalize_cell_value(c.value, c.number_format) for c in row_cells[:max_cols]]
                        cols_truncated = True
                    else:
                        row_values = [normalize_cell_value(c.value, c.number_format) for c in row_cells]

                    values.append(row_values)

                for row_idx, row_cells in enumerate(worksheet_formulas.iter_rows(), start=1):
                    if row_idx > row_limit:
                        break

                    for col_idx, cell in enumerate(row_cells, start=1):
                        if max_cols is not None and col_idx > max_cols:
                            break

                        if isinstance(cell.value, str) and cell.value.startswith("="):
                            cell_ref = f"{get_column_letter(col_idx)}{row_idx}"
                            formulas_dict[cell_ref] = cell.value
            else:
                for row_idx, row_cells in enumerate(worksheet_values.iter_rows(), start=1):
                    if row_idx > row_limit:
                        logger.info(f"Stopped at row {row_limit} (max_rows limit reached)")
                        rows_truncated = True
                        break

                    if max_cols is not None and len(row_cells) > max_cols:
                        row_values = [normalize_cell_value(c.value, c.number_format) for c in row_cells[:max_cols]]
                        cols_truncated = True
                    else:
                        row_values = [normalize_cell_value(c.value, c.number_format) for c in row_cells]

                    values.append(row_values)

            values = trim_empty_trailing_data(values, formulas_dict if include_formulas else None)

            warning = None

            # The cached values may be missing, e.g. for a file written without a spreadsheet application.
            if not values and not include_formulas:
                try:
                    formula_values, formula_count = _read_formulas_as_values(
                        file_bytes,
                        tab_index,
                        max_rows,
                        max_cols,
                    )
                    if formula_count > 0:
                        recalc_values = _try_recalculate_and_read(
                            file_bytes,
                            tab_index,
                            max_rows,
                            max_cols,
                        )
                        if recalc_values:
                            values = recalc_values
                            logger.info(f"Recovered {len(values)} rows via LibreOffice recalculation")
                        else:
                            values = trim_empty_trailing_data(formula_values)
                            warning = (
                                f"Sheet contains {formula_count} formula "
                                f"cell(s) but cached values are not "
                                f"available. Showing formula strings "
                                f"instead of computed values."
                            )
                            logger.info(f"Falling back to formula strings for {formula_count} formula cells")
                except Exception as exc:
                    logger.warning(f"Formula fallback failed: {exc}")

            num_rows = len(values)
            num_cols = max(len(row) for row in values) if values else 0

            workbook_values.close()
            if workbook_formulas:
                workbook_formulas.close()
            return RangeRead(
                range="all",
                values=values,
                formulas=formulas_dict if (formulas_dict and include_formulas) else None,
                compact=compact,
                truncated=rows_truncated or cols_truncated,
                rows_returned=num_rows,
                cols_returned=num_cols,
                warning=warning,
            )

        cell_range = cell_range.strip().upper()

        if ":" in cell_range:
            try:
                cell_obj_values = worksheet_values[cell_range]
                cell_obj_formulas = worksheet_formulas[cell_range] if worksheet_formulas else None

                values = []
                formulas_dict = {} if include_formulas else None
                rows_truncated = False
                cols_truncated = False

                if not isinstance(cell_obj_values, tuple):
                    cell_obj_values = (cell_obj_values,)
                if cell_obj_formulas and not isinstance(cell_obj_formulas, tuple):
                    cell_obj_formulas = (cell_obj_formulas,)

                row_count = 0
                for row_idx, row in enumerate(cell_obj_values):
                    if max_rows is not None and row_count >= max_rows:
                        logger.info(f"Stopped at row {max_rows} (max_rows limit reached)")
                        rows_truncated = True
                        break
                    row_count += 1  # noqa: SIM113 - the rows read so far, checked against max_rows

                    if isinstance(row, tuple):
                        row_values = []
                        for col_idx, cell in enumerate(row):
                            if max_cols is not None and col_idx >= max_cols:
                                cols_truncated = True
                                break

                            row_values.append(normalize_cell_value(cell.value, cell.number_format))

                        values.append(row_values)

                        if include_formulas and cell_obj_formulas:
                            formula_row = cell_obj_formulas[row_idx]
                            if isinstance(formula_row, tuple):
                                for col_idx, formula_cell in enumerate(formula_row):
                                    if max_cols is not None and col_idx >= max_cols:
                                        break
                                    if isinstance(formula_cell.value, str) and formula_cell.value.startswith("="):
                                        formulas_dict[formula_cell.coordinate] = formula_cell.value
                            else:
                                if isinstance(formula_row.value, str) and formula_row.value.startswith("="):
                                    formulas_dict[formula_row.coordinate] = formula_row.value
                    else:
                        values.append([normalize_cell_value(row.value, row.number_format)])

                        if include_formulas and cell_obj_formulas:
                            formula_cell = cell_obj_formulas[row_idx]
                            if isinstance(formula_cell.value, str) and formula_cell.value.startswith("="):
                                formulas_dict[formula_cell.coordinate] = formula_cell.value

                num_rows = len(values)
                num_cols = max(len(row) for row in values) if values else 0

                workbook_values.close()
                if workbook_formulas:
                    workbook_formulas.close()
                return RangeRead(
                    range=cell_range,
                    values=values,
                    formulas=formulas_dict if (formulas_dict and include_formulas) else None,
                    compact=compact,
                    truncated=rows_truncated or cols_truncated,
                    rows_returned=num_rows,
                    cols_returned=num_cols,
                )
            except Exception as exc:
                workbook_values.close()
                if workbook_formulas:
                    workbook_formulas.close()
                raise Refusal(
                    "invalid_input", f"Invalid cell range '{cell_range}': {exc!r}", field="input.cell_range"
                ) from exc
        else:
            try:
                cell_value_obj = worksheet_values[cell_range]
                cell_value = normalize_cell_value(cell_value_obj.value, cell_value_obj.number_format)

                formula = None
                if include_formulas and worksheet_formulas:
                    cell_formula_obj = worksheet_formulas[cell_range]
                    if isinstance(cell_formula_obj.value, str) and cell_formula_obj.value.startswith("="):
                        formula = cell_formula_obj.value

                workbook_values.close()
                if workbook_formulas:
                    workbook_formulas.close()
                return CellRead(cell=cell_range, value=cell_value, formula=formula, compact=compact)
            except Exception as exc:
                workbook_values.close()
                if workbook_formulas:
                    workbook_formulas.close()
                raise Refusal(
                    "invalid_input", f"Invalid cell reference '{cell_range}': {exc!r}", field="input.cell_range"
                ) from exc

    except Refusal:
        raise
    except Exception as exc:
        try:
            workbook_values.close()
        except Exception:
            pass
        try:
            if workbook_formulas:
                workbook_formulas.close()
        except Exception:
            pass
        raise failed("Unexpected error", exc) from exc
