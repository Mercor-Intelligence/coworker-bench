"""The cell reference the cell tools take."""

import re

from app_kit.tool import Refusal

_CELL_PATTERN = re.compile(r"^[A-Za-z]+[1-9][0-9]*$")


def check_cell(cell: object) -> str:
    """The cell reference in uppercase, or a refusal."""
    if not isinstance(cell, str) or not cell:
        raise Refusal("invalid_input", "Cell reference is required", field="cell")
    cell = cell.strip().upper()
    if not _CELL_PATTERN.match(cell):
        raise Refusal(
            "invalid_input",
            "Cell must be a valid Excel reference like 'A1' (column letters followed by row number)",
            field="cell",
        )
    return cell
