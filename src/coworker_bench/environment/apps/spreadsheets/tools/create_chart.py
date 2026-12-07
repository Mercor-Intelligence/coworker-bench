from io import BytesIO
from typing import Literal

from app_kit.tool import Refusal, kit_tool
from mcp_schema import FlatBaseModel
from models.answers import ChartCreated
from openpyxl import load_workbook
from openpyxl.chart import BarChart, LineChart, PieChart
from openpyxl.chart.reference import Reference
from pydantic import Field
from utils.files import read_file, save_workbook
from utils.refusals import check_file_path, existing_file, failed, refusing_failures

ChartType = Literal["bar", "line", "pie"]


def _create_chart_object(chart_type: ChartType):
    """Create the appropriate chart object based on type."""
    if chart_type == "bar":
        chart = BarChart()
        chart.type = "col"
        return chart
    elif chart_type == "line":
        return LineChart()
    elif chart_type == "pie":
        return PieChart()
    else:
        raise ValueError(f"Unsupported chart type: {chart_type}")


class CreateChartInput(FlatBaseModel):
    file_path: str = Field(
        ...,
        description="Absolute path to the .xlsx file starting with '/' (e.g., '/data/report.xlsx')",
    )
    sheet: str = Field(
        ...,
        description="Name of the worksheet tab containing the source data for the chart (e.g., 'Sheet1', 'Sales Data'). Sheet must exist",
    )
    data_range: str = Field(
        ...,
        description="Cell range containing chart data in A1:Z99 notation (e.g., 'A1:C10', 'B2:E20'). Must be a bounded rectangular range. First column typically contains category labels, other columns contain data series",
    )
    chart_type: ChartType = Field(
        "bar",
        description="Type of chart to create. Valid values: 'bar' (vertical bar/column chart, default), 'line' (line chart), 'pie' (pie chart)",
    )
    title: str | None = Field(
        None,
        description="Title displayed above the chart (e.g., 'Monthly Sales'). If null, chart type name is used",
    )
    position: str = Field(
        "E2",
        description="Cell reference for top-left corner of the chart (e.g., 'E2', 'G5'). Default is 'E2'. Chart is placed in the same sheet as the data",
    )
    categories_column: int | None = Field(
        None,
        description="1-based column index within data_range for category labels (X-axis). Default (null) uses first column as categories. Set to 0 to skip categories entirely. For pie charts, this determines slice labels",
    )
    include_header: bool = Field(
        True,
        description="If true (default), first row of data_range is treated as series names/labels. If false, all rows are data. When true, data_range must contain at least 2 rows",
    )


@kit_tool(data=ChartCreated)
def create_chart(input: CreateChartInput) -> ChartCreated:
    """Add a bar, line or pie chart to a tab, drawn from a range of cells."""
    with refusing_failures():
        return _create_chart(input)


def _create_chart(input: CreateChartInput) -> ChartCreated:
    file_path = input.file_path
    sheet = input.sheet
    data_range = input.data_range
    chart_type = input.chart_type
    title = input.title
    position = input.position
    categories_column = input.categories_column
    include_header = input.include_header

    check_file_path(file_path, at="input.")

    if not isinstance(sheet, str) or not sheet.strip():
        raise Refusal("invalid_input", "Sheet name is required", field="input.sheet")

    if not isinstance(data_range, str) or ":" not in data_range:
        raise Refusal("invalid_input", "Data range must be a valid range like 'A1:C10'", field="input.data_range")

    valid_chart_types = {"bar", "line", "pie"}
    if chart_type not in valid_chart_types:
        raise Refusal(
            "invalid_input", f"Chart type must be one of: {sorted(valid_chart_types)}", field="input.chart_type"
        )

    target_path = existing_file(file_path, at="input.")
    try:
        file_bytes = read_file(target_path)
    except Exception as exc:
        raise failed("Failed to read spreadsheet", exc) from exc

    try:
        workbook = load_workbook(BytesIO(file_bytes))
    except Exception as exc:
        raise failed("Failed to open spreadsheet", exc, "invalid_input") from exc

    if sheet not in workbook.sheetnames:
        workbook.close()
        raise Refusal("not_found", f"Sheet '{sheet}' does not exist", field="input.sheet")

    worksheet = workbook[sheet]

    try:
        from openpyxl.utils import range_boundaries

        min_col, min_row, max_col, max_row = range_boundaries(data_range.upper())
    except Exception as exc:
        workbook.close()
        raise Refusal("invalid_input", f"Invalid data range '{data_range}': {exc!r}", field="input.data_range") from exc

    if None in (min_col, min_row, max_col, max_row):
        workbook.close()
        raise Refusal(
            "invalid_input",
            f"Data range '{data_range}' must be a bounded rectangular range like 'A1:C10'. "
            "Unbounded ranges (e.g., '1:10' or 'A:C') are not supported.",
            field="input.data_range",
        )

    assert min_col is not None
    assert min_row is not None
    assert max_col is not None
    assert max_row is not None

    try:
        chart = _create_chart_object(chart_type)
    except Exception as exc:
        workbook.close()
        raise failed("Failed to create chart", exc) from exc

    if include_header and min_row == max_row:
        workbook.close()
        raise Refusal(
            "invalid_input",
            f"Data range '{data_range}' has only one row but include_header=True. "
            "Either provide at least 2 rows of data or set include_header=False.",
            field="input.data_range",
        )

    if categories_column is not None and categories_column < 0:
        workbook.close()
        raise Refusal(
            "invalid_input",
            f"categories_column must be non-negative, got: {categories_column}",
            field="input.categories_column",
        )

    num_cols = max_col - min_col + 1

    if categories_column is not None and categories_column > num_cols:
        workbook.close()
        raise Refusal(
            "invalid_input",
            f"categories_column must not exceed the number of columns in the data range. "
            f"Got categories_column={categories_column}, but data range '{data_range}' has only {num_cols} column(s).",
            field="input.categories_column",
        )

    if categories_column is None or categories_column > 0:
        if num_cols < 2:
            workbook.close()
            raise Refusal(
                "invalid_input",
                f"Data range '{data_range}' has only {num_cols} column(s). "
                "When using category labels, provide at least 2 columns (1 for categories, 1+ for data), "
                "or set categories_column=0 to skip categories.",
                field="input.data_range",
            )

    try:
        if title:
            chart.title = title

        data_start_row = min_row + 1 if include_header else min_row

        if categories_column is None:
            cat_col = min_col
        elif categories_column == 0:
            cat_col = None
        else:
            cat_col = min_col + categories_column - 1

        if chart_type == "pie":
            data_col = min_col + 1 if cat_col == min_col else min_col
            data = Reference(
                worksheet,
                min_col=data_col,
                min_row=min_row if include_header else data_start_row,
                max_row=max_row,
            )
            chart.add_data(data, titles_from_data=include_header)

            if cat_col:
                cats = Reference(worksheet, min_col=cat_col, min_row=data_start_row, max_row=max_row)
                chart.set_categories(cats)
        else:
            data_min_col = min_col + 1 if cat_col == min_col else min_col
            data = Reference(
                worksheet,
                min_col=data_min_col,
                max_col=max_col,
                min_row=min_row if include_header else data_start_row,
                max_row=max_row,
            )
            chart.add_data(data, titles_from_data=include_header)

            if cat_col:
                cats = Reference(worksheet, min_col=cat_col, min_row=data_start_row, max_row=max_row)
                chart.set_categories(cats)

        worksheet.add_chart(chart, position.upper())  # type: ignore[call-arg]

    except Exception as exc:
        workbook.close()
        raise failed("Failed to create chart", exc, "invalid_input") from exc

    try:
        save_workbook(workbook, target_path)
        return ChartCreated(
            file_path=file_path, sheet=sheet, chart_type=chart_type, title=title, position=position.upper()
        )
    except Exception as exc:
        raise failed("Failed to save spreadsheet", exc) from exc
    finally:
        workbook.close()
