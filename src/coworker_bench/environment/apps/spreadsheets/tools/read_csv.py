import csv
from typing import Any

from app_kit.tool import Refusal, kit_tool
from mcp_schema import FlatBaseModel
from mcp_tenancy import open_in_root
from models.answers import CsvRead, csv_read_text
from pydantic import Field
from utils.helpers import trim_empty_trailing_data
from utils.refusals import check_file_path, existing_file, failed, refusing_failures


class ReadCsvInput(FlatBaseModel):
    file_path: str = Field(
        ...,
        description="Absolute path to the .csv file starting with '/' (e.g., '/data/input.csv')",
    )
    delimiter: str = Field(
        ",",
        description="Column delimiter character. Default is ',' (comma). Use '\\t' for tab-delimited files, ';' for semicolon-separated",
    )
    encoding: str = Field(
        "utf-8",
        description="File character encoding (e.g., 'utf-8', 'utf-8-sig', 'latin-1', 'cp1252'). Default is 'utf-8'",
    )
    has_header: bool = Field(
        True,
        description="If true (default), treats first row as column headers. If false, all rows are data rows",
    )
    row_limit: int | None = Field(
        1000,
        description="Maximum number of data rows to return (default 1000, null for no limit). Header row does NOT count toward this limit. Examples: has_header=True + row_limit=100 returns 101 rows total (1 header + 100 data). has_header=False + row_limit=100 returns 100 rows total.",
    )
    compact: bool = Field(
        False,
        description="If true, use compact CSV-style output without table formatting. Default is false (table format)",
    )


@kit_tool(data=CsvRead, render=csv_read_text)
def read_csv(input: ReadCsvInput) -> CsvRead:
    """Read a CSV file's rows. You can set the delimiter and the text encoding."""
    with refusing_failures():
        return _read_csv(input)


def _read_csv(input: ReadCsvInput) -> CsvRead:
    file_path = input.file_path
    delimiter = input.delimiter
    encoding = input.encoding
    has_header = input.has_header
    row_limit = input.row_limit
    compact = input.compact

    check_file_path(file_path, ".csv", at="input.")

    if not isinstance(delimiter, str) or len(delimiter) == 0:
        raise Refusal("invalid_input", "Delimiter must be a non-empty string", field="input.delimiter")
    if delimiter == "\\t":
        delimiter = "\t"

    if not isinstance(encoding, str) or not encoding:
        raise Refusal("invalid_input", "Encoding must be a non-empty string", field="input.encoding")

    if row_limit is not None and (not isinstance(row_limit, int) or row_limit < 0):
        raise Refusal("invalid_input", "Row limit must be a non-negative integer", field="input.row_limit")

    target_path = existing_file(file_path, at="input.")

    try:
        with open(open_in_root(target_path), encoding=encoding, newline="") as csvfile:
            reader = csv.reader(csvfile, delimiter=delimiter)

            headers: list[str] | None = None
            values: list[list[Any]] = []

            rows_read = 0
            truncated = False
            for row_idx, row in enumerate(reader):
                if row_idx == 0 and has_header:
                    headers = row
                    continue

                if row_limit is not None and rows_read >= row_limit:
                    # Another row is waiting at the limit, so rows are being dropped.
                    truncated = True
                    break

                values.append([_parse_cell_value(cell) for cell in row])
                rows_read += 1

        values = trim_empty_trailing_data(values)

        column_count = 0
        if headers:
            column_count = len(headers)
        elif values:
            column_count = max(len(row) for row in values)

        return CsvRead(
            file_path=file_path,
            headers=headers,
            values=values,
            row_count=len(values),
            column_count=column_count,
            compact=compact,
            truncated=truncated,
            rows_returned=len(values),
        )

    except UnicodeDecodeError as exc:
        raise Refusal(
            "invalid_input",
            f"Failed to decode file with encoding '{encoding}': {exc!r}. Try a different encoding (e.g., 'latin-1', 'cp1252', 'utf-8-sig').",
            field="input.encoding",
        ) from exc
    except csv.Error as exc:
        raise Refusal("invalid_input", f"Failed to parse CSV: {exc!r}", field="input.file_path") from exc
    except Exception as exc:
        raise failed(
            "Unexpected error reading CSV", exc, "invalid_input" if isinstance(exc, LookupError) else "internal"
        ) from exc


def _parse_cell_value(value: str) -> Any:
    """Attempt to parse a CSV cell value to appropriate Python type."""
    if value == "":
        return None
    try:
        return int(value)
    except ValueError:
        pass

    try:
        return float(value)
    except ValueError:
        pass
    return value
