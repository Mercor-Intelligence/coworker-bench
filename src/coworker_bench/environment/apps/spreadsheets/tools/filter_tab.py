"""Filter data from a spreadsheet worksheet based on conditions."""

import re
from io import BytesIO
from typing import Any

from app_kit.tool import Refusal, kit_tool
from loguru import logger
from mcp_schema import FlatBaseModel
from mcp_tenancy import stat_in_root
from models.answers import TabFiltered, tab_filtered_text
from models.sheet import FilterCondition
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter, range_boundaries
from openpyxl.worksheet.filters import (
    CustomFilter,
    CustomFilters,
    FilterColumn,
    Filters,
)
from pydantic import Field, TypeAdapter
from utils.files import STALE_TABS, read_file, save_workbook, tabs_moved
from utils.helpers import normalize_cell_value, trim_empty_trailing_data
from utils.refusals import check_file_path, check_tab_index, existing_file, failed, refusing_failures, tab_out_of_range

LARGE_FILE_WARNING_BYTES = 3 * 1024 * 1024 * 1024

_COLUMN_LETTER_PATTERN = re.compile(r"^[A-Za-z]+$")

_filter_condition_adapter = TypeAdapter(list[FilterCondition])

_OPERATOR_TO_CUSTOM_FILTER: dict[str, str | None] = {
    "equals": "equal",
    "not_equals": "notEqual",
    "greater_than": "greaterThan",
    "less_than": "lessThan",
    "greater_than_or_equal": "greaterThanOrEqual",
    "less_than_or_equal": "lessThanOrEqual",
    # String operators use wildcards with 'equal' operator
    "contains": "equal",  # *value*
    "not_contains": "notEqual",  # *value*
    "starts_with": "equal",  # value*
    "ends_with": "equal",  # *value
    "is_empty": None,
    "is_not_empty": None,
}


def _build_filter_column(col_id: int, conditions: list[FilterCondition], match_all: bool) -> FilterColumn | None:
    """Build a FilterColumn for one column. OOXML allows 2 customFilters at most, so only the first 2 conditions persist; runtime filtering applies all."""
    _MAX_CUSTOM_FILTERS = 2

    if not conditions:
        return None

    custom_filters: list[CustomFilter] = []
    filter_values: list[str] = []
    show_blank = False

    for cond in conditions:
        operator = cond.operator
        value = cond.value

        if operator == "is_empty":
            show_blank = True
            continue
        elif operator == "is_not_empty":
            # Excel filters cannot express "is not empty"; it is applied only at runtime.
            continue

        cf_operator = _OPERATOR_TO_CUSTOM_FILTER.get(operator)
        if cf_operator is None:
            continue

        if operator == "contains" or operator == "not_contains":
            val_str = f"*{value}*"
        elif operator == "starts_with":
            val_str = f"{value}*"
        elif operator == "ends_with":
            val_str = f"*{value}"
        elif operator == "equals":
            filter_values.append(str(value))
            continue
        else:
            val_str = str(value) if value is not None else ""

        custom_filters.append(CustomFilter(operator=cf_operator, val=val_str))

    col = FilterColumn(colId=col_id)

    if filter_values and not custom_filters and not show_blank:
        col.filters = Filters(filter=filter_values, blank=False)
        return col

    if filter_values and not custom_filters and show_blank:
        col.filters = Filters(filter=filter_values, blank=True)
        return col

    if custom_filters or (filter_values and custom_filters):
        for val in filter_values:
            custom_filters.append(CustomFilter(operator="equal", val=val))

        if len(custom_filters) > _MAX_CUSTOM_FILTERS:
            logger.warning(
                f"Column {col_id} has {len(custom_filters)} custom filter conditions, "
                f"but OOXML spec limits customFilters to {_MAX_CUSTOM_FILTERS}. "
                f"Only the first {_MAX_CUSTOM_FILTERS} will be persisted to Excel."
            )
            custom_filters = custom_filters[:_MAX_CUSTOM_FILTERS]

        cfs = CustomFilters(customFilter=custom_filters)
        if len(custom_filters) > 1:
            # openpyxl uses _and (leading underscore) since 'and' is a Python reserved word
            cfs._and = match_all
        col.customFilters = cfs

        # Excel allows no blank filter beside custom filters on one FilterColumn; show_blank is dropped.
        return col

    if show_blank:
        col.filters = Filters(blank=True)
        return col

    return None


def _is_column_letter(value: str) -> bool:
    """Check if a string is a valid Excel column letter (A, B, AA, etc.)."""
    return bool(_COLUMN_LETTER_PATTERN.match(value))


def _resolve_column_index(
    column: str,
    headers: list[str] | None,
    use_headers: bool,
    num_cols: int,
    range_start_col: int = 1,
) -> tuple[int | None, str | None]:
    """Resolve a column letter or header name to a 0-based index within the data range."""
    # When use_headers is enabled, try header name lookup FIRST
    # This prevents short header names like "ID", "Qty", "Amt" from being
    # misinterpreted as Excel column letters (ID=238, etc.)
    if use_headers and headers:
        column_lower = column.lower()
        for idx, header in enumerate(headers):
            if header is not None and str(header).lower() == column_lower:
                return idx, None

    if _is_column_letter(column):
        try:
            sheet_col_1based = column_index_from_string(column.upper())
            col_idx = sheet_col_1based - range_start_col
            if 0 <= col_idx < num_cols:
                return col_idx, None
            else:
                available_cols = ", ".join(get_column_letter(range_start_col + i) for i in range(min(num_cols, 10)))
                if num_cols > 10:
                    available_cols += f"... ({num_cols} columns total)"
                return (
                    None,
                    f"Column '{column}' is out of range. Available columns: {available_cols}",
                )
        except ValueError:
            pass

    if use_headers and headers:
        available_headers = ", ".join(f"'{h}'" for h in headers[:10] if h)
        if len(headers) > 10:
            available_headers += f"... ({len(headers)} headers total)"
        available_cols = ", ".join(get_column_letter(range_start_col + i) for i in range(min(num_cols, 10)))
        return None, (
            f"Column '{column}' not found. "
            f"Available headers: {available_headers}. "
            f"Or use column letters: {available_cols}"
        )
    else:
        available_cols = ", ".join(get_column_letter(range_start_col + i) for i in range(min(num_cols, 10)))
        if num_cols > 10:
            available_cols += f"... ({num_cols} columns total)"
        return None, f"Column '{column}' not found. Available columns: {available_cols}"


def _equal_values(cell_value: Any, filter_value: Any) -> bool:
    """Whether a cell equals the filter value.

    A numeric cell is compared as a number, so 5 matches "5.0". Any other cell is compared as
    case-insensitive text, so the text "02134" does not match "2134".
    """
    if isinstance(cell_value, (int, float)) and not isinstance(cell_value, bool):
        try:
            return float(cell_value) == float(filter_value)
        except (ValueError, TypeError):
            pass
    return str(cell_value).lower() == str(filter_value).lower()


def _evaluate_condition(cell_value: Any, operator: str, filter_value: Any) -> bool:
    """Whether one cell value satisfies one filter condition."""
    if operator == "is_empty":
        return cell_value is None or cell_value == ""
    if operator == "is_not_empty":
        return cell_value is not None and cell_value != ""

    if filter_value is None:
        return False

    if operator == "contains":
        if cell_value is None:
            return False
        return str(filter_value).lower() in str(cell_value).lower()

    if operator == "not_contains":
        if cell_value is None:
            return True
        return str(filter_value).lower() not in str(cell_value).lower()

    if operator == "starts_with":
        if cell_value is None:
            return False
        return str(cell_value).lower().startswith(str(filter_value).lower())

    if operator == "ends_with":
        if cell_value is None:
            return False
        return str(cell_value).lower().endswith(str(filter_value).lower())

    if operator == "equals":
        if cell_value is None and filter_value is None:
            return True
        if cell_value is None or filter_value is None:
            return False
        return _equal_values(cell_value, filter_value)

    if operator == "not_equals":
        if cell_value is None and filter_value is None:
            return False
        if cell_value is None or filter_value is None:
            return True
        return not _equal_values(cell_value, filter_value)

    if operator in (
        "greater_than",
        "less_than",
        "greater_than_or_equal",
        "less_than_or_equal",
    ):
        if cell_value is None:
            return False
        try:
            cell_num = float(cell_value)
            filter_num = float(filter_value)
        except (ValueError, TypeError):
            return False

        if operator == "greater_than":
            return cell_num > filter_num
        if operator == "less_than":
            return cell_num < filter_num
        if operator == "greater_than_or_equal":
            return cell_num >= filter_num
        if operator == "less_than_or_equal":
            return cell_num <= filter_num

    return False


def _apply_filters(
    row: list[Any],
    conditions: list[FilterCondition],
    column_indices: dict[str, int],
    match_all: bool,
) -> bool:
    """Whether a row passes the conditions, using pre-computed column indices."""
    if not conditions:
        return True

    results = []
    for condition in conditions:
        col_idx = column_indices.get(condition.column)
        if col_idx is None:
            results.append(False)
            continue

        cell_value = row[col_idx] if col_idx < len(row) else None
        result = _evaluate_condition(cell_value, condition.operator, condition.value)
        results.append(result)

    if match_all:
        return all(results)
    else:
        return any(results)


class FilterTabInput(FlatBaseModel):
    file_path: str = Field(
        ...,
        description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx')",
    )
    tab_index: int = Field(
        ...,
        description="0-based worksheet tab index (e.g., 0 for first tab)",
        ge=0,
    )
    filters: list[dict[str, Any]] = Field(
        ...,
        description=(
            "List of filter condition objects. Each condition has: "
            "'column' (column letter like 'A' or header name if use_headers=true), "
            "'operator' (see valid operators below), "
            "'value' (comparison value, optional for is_empty/is_not_empty). "
            "Valid operators: 'equals', 'not_equals', 'greater_than', 'less_than', "
            "'greater_than_or_equal', 'less_than_or_equal', 'contains', 'not_contains', "
            "'starts_with', 'ends_with', 'is_empty', 'is_not_empty'"
        ),
    )
    cell_range: str | None = Field(
        None,
        description="Cell range to filter within (e.g., 'A1:D100', 'B5:F50'). If null, filters entire worksheet. Must be a range (A1:B10), not a single cell",
    )
    match_all: bool = Field(
        True,
        description="If true (default), all filter conditions must match for a row to be included (AND logic). If false, any matching condition includes the row (OR logic)",
    )
    use_headers: bool = Field(
        True,
        description="If true (default), first row is treated as column headers, excluded from filtered results, and column names in filter conditions can reference header values (case-insensitive)",
    )
    include_diagnostics: bool = Field(
        False,
        description="If true and no row matches, explain why. Default: false.",
    )
    compact: bool = Field(
        False,
        description="Use compact CSV-style output without formatting (default False)",
    )


@kit_tool(data=TabFiltered, render=tab_filtered_text)
def filter_tab(input: FilterTabInput) -> TabFiltered:
    """Return the rows of a tab that match conditions on its columns. The filter is also saved in the file, as Excel's own filter."""
    with refusing_failures():
        return _filter_tab(input)


def _filter_tab(input: FilterTabInput) -> TabFiltered:
    file_path = input.file_path
    tab_index = input.tab_index
    filters = input.filters
    cell_range = input.cell_range
    match_all = input.match_all
    use_headers = input.use_headers
    include_diagnostics = input.include_diagnostics
    compact = input.compact

    check_file_path(file_path, at="input.")
    check_tab_index(tab_index, at="input.")

    if not isinstance(filters, list):
        raise Refusal("invalid_input", "Filters must be a list", field="input.filters")
    if not filters:
        raise Refusal("invalid_input", "At least one filter condition is required", field="input.filters")

    try:
        conditions = _filter_condition_adapter.validate_python(filters)
    except Exception as exc:
        raise failed("Invalid filter conditions", exc, "invalid_input") from exc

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
        workbook = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise failed("Failed to load workbook", exc, "invalid_input") from exc

    if tabs_moved(target_path, workbook):
        workbook.close()
        raise Refusal("conflict", STALE_TABS, field="input.tab_index")

    try:
        if tab_index >= len(workbook.sheetnames):
            sheet_count = len(workbook.sheetnames)
            workbook.close()
            raise tab_out_of_range(tab_index, sheet_count, at="input.")

        sheet_name = workbook.sheetnames[tab_index]
        worksheet = workbook[sheet_name]

        all_rows: list[list[Any]] = []
        range_str = "all"
        range_start_col = 1

        if cell_range is not None:
            cell_range = cell_range.strip().upper()
            range_str = cell_range

            if ":" not in cell_range:
                workbook.close()
                raise Refusal(
                    "invalid_input",
                    "Cell range must be a range like 'A1:D100', not a single cell",
                    field="input.cell_range",
                )

            try:
                min_col, _min_row, _max_col, _max_row = range_boundaries(cell_range)
                if min_col is not None:
                    range_start_col = min_col

                cell_obj = worksheet[cell_range]
                if not isinstance(cell_obj, tuple):
                    cell_obj = (cell_obj,)

                for row in cell_obj:
                    if isinstance(row, tuple):
                        all_rows.append([normalize_cell_value(cell.value, cell.number_format) for cell in row])
                    else:
                        all_rows.append([normalize_cell_value(row.value, row.number_format)])
            except Exception as exc:
                workbook.close()
                raise Refusal(
                    "invalid_input", f"Invalid cell range '{cell_range}': {exc!r}", field="input.cell_range"
                ) from exc
        else:
            for row in worksheet.iter_rows():
                all_rows.append([normalize_cell_value(cell.value, cell.number_format) for cell in row])

        workbook.close()

        all_rows = trim_empty_trailing_data(all_rows)

        if not all_rows:
            return TabFiltered(
                range=range_str,
                filters_applied=len(conditions),
                rows_matched=0,
                total_rows=0,
                values=[],
                headers=None,
                compact=compact,
            )

        headers: list[str] | None = None
        data_rows = all_rows

        if use_headers and all_rows:
            headers = [str(v) if v is not None else "" for v in all_rows[0]]
            data_rows = all_rows[1:]

        num_cols = max(len(row) for row in all_rows) if all_rows else 0

        column_errors: list[str] = []
        column_indices: dict[str, int] = {}
        for condition in conditions:
            if condition.column not in column_indices:
                col_idx, error = _resolve_column_index(
                    condition.column, headers, use_headers, num_cols, range_start_col
                )
                if col_idx is not None:
                    column_indices[condition.column] = col_idx
                elif error and error not in column_errors:
                    column_errors.append(error)

        if column_errors:
            raise Refusal("invalid_input", "Filter error: " + "; ".join(column_errors), field="input.filters")

        matched_rows: list[list[Any]] = []
        for row in data_rows:
            if _apply_filters(row, conditions, column_indices, match_all):
                matched_rows.append(row)

        # Persist the filter in the file only after validation and filtering succeed, so a failed call leaves the source file untouched.
        if cell_range is not None or all_rows:
            try:
                wb_write = load_workbook(BytesIO(file_bytes))
                ws_write = wb_write[sheet_name]

                if cell_range is not None:
                    ws_write.auto_filter.ref = cell_range
                else:
                    af_num_cols = max(len(row) for row in all_rows)
                    af_num_rows = len(all_rows)
                    last_col = get_column_letter(af_num_cols)
                    ws_write.auto_filter.ref = f"A1:{last_col}{af_num_rows}"

                conditions_by_col: dict[int, list[FilterCondition]] = {}
                for cond in conditions:
                    col_idx = column_indices.get(cond.column)
                    if col_idx is not None:
                        if col_idx not in conditions_by_col:
                            conditions_by_col[col_idx] = []
                        conditions_by_col[col_idx].append(cond)

                ws_write.auto_filter.filterColumn = []

                for col_idx, col_conditions in conditions_by_col.items():
                    filter_col = _build_filter_column(
                        col_id=col_idx,
                        conditions=col_conditions,
                        match_all=match_all,
                    )
                    if filter_col is not None:
                        ws_write.auto_filter.filterColumn.append(filter_col)

                save_workbook(wb_write, target_path)
                wb_write.close()
            except Exception as exc:
                logger.warning(f"Failed to set auto_filter on file: {exc!r}")

        diagnostic: str | None = None
        if include_diagnostics and len(matched_rows) == 0 and data_rows:
            diag_parts = []
            for condition in conditions:
                col_idx = column_indices.get(condition.column)
                if col_idx is not None:
                    sample_values = []
                    for row in data_rows[:10]:
                        if col_idx < len(row) and row[col_idx] is not None:
                            val = row[col_idx]
                            val_type = type(val).__name__
                            sample_values.append(f"{val!r} ({val_type})")
                            if len(sample_values) >= 5:
                                break
                    if sample_values:
                        col_name = condition.column
                        if headers and col_idx < len(headers):
                            col_name = f"{headers[col_idx]} (column {get_column_letter(col_idx + 1)})"
                        diag_parts.append(f"Column '{col_name}' sample values: {', '.join(sample_values)}")
                    else:
                        diag_parts.append(f"Column '{condition.column}' has no values in first 10 rows")
            if diag_parts:
                diagnostic = (
                    "No rows matched. Debug info:\n"
                    + "\n".join(f"  - {p}" for p in diag_parts)
                    + f"\nFilter attempted: {', '.join(f'{c.column} {c.operator} {c.value!r}' for c in conditions)}"
                )

        return TabFiltered(
            range=range_str,
            filters_applied=len(conditions),
            rows_matched=len(matched_rows),
            total_rows=len(data_rows),
            values=matched_rows,
            headers=headers,
            diagnostic=diagnostic,
            compact=compact,
        )

    except Refusal:
        raise
    except Exception as exc:
        try:
            workbook.close()
        except Exception:
            pass
        raise failed("Unexpected error", exc) from exc
