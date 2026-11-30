import contextlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
from datetime import datetime, time
from pathlib import Path
from typing import Any

from loguru import logger
from openpyxl.styles.numbers import is_date_format
from openpyxl.utils.datetime import from_excel
from utils.new_functions import NetworkFunctionError, with_prefixes
from utils.simclock import world_now
from utils.world_dates import pin_dates, unpin_dates

# Characters Excel does not allow in a tab name, and its length limit.
INVALID_TAB_NAME_CHARS = "/\\?*[]:"
MAX_TAB_NAME_LENGTH = 31


def tab_name_error(name: str) -> str | None:
    """Why `name` cannot be a tab name, or None when it can."""
    if len(name) > MAX_TAB_NAME_LENGTH:
        return f"Tab name cannot exceed {MAX_TAB_NAME_LENGTH} characters"
    for char in INVALID_TAB_NAME_CHARS:
        if char in name:
            return f"Tab name cannot contain '{char}'"
    return None


def clashing_tab(name: str, existing_names: list[str]) -> str | None:
    """The existing tab whose name equals `name` ignoring case (Excel and openpyxl treat them as one), or None."""
    for existing in existing_names:
        if existing.lower() == name.lower():
            return existing
    return None


# Matches Google Sheets DUMMYFUNCTION wrappers exported to .xlsx.
_DUMMYFUNCTION_RE = re.compile(
    r'^\{?=IFERROR\(__xludf\.DUMMYFUNCTION\(".*?"\)\s*,\s*(.+)\)\}?$',
    re.DOTALL,
)

_MIN_SERIAL_DATE = 1.0
_MAX_SERIAL_DATE = 2_958_465.0


def _extract_dummyfunction_fallback(formula: str) -> str | float | None:
    """The cached fallback of a Google Sheets DUMMYFUNCTION wrapper (a float if numeric), or None when there is none."""
    match = _DUMMYFUNCTION_RE.match(formula)
    if not match:
        return None

    fallback = match.group(1).strip()

    # Google Sheets stores '"""COMPUTED_VALUE"""' when there is no real cached value.
    cleaned = fallback.strip('"')
    if cleaned.upper() in ("COMPUTED_VALUE", ""):
        return None

    try:
        return float(fallback)
    except ValueError:
        pass

    if len(fallback) >= 2 and fallback[0] == '"' and fallback[-1] == '"':
        return fallback[1:-1]

    return fallback


def _format_datetime(dt: datetime) -> str:
    """ISO date for a midnight time, otherwise date and time without fractional seconds."""
    if dt.time() == time(0, 0):
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def normalize_cell_value(value: Any, number_format: str | None = None) -> Any:
    """Make a raw openpyxl cell value readable: ISO dates, serial dates by number format, DUMMYFUNCTION fallbacks."""
    if value is None:
        return None

    if isinstance(value, datetime):
        return _format_datetime(value)

    if isinstance(value, (int, float)) and not isinstance(value, bool) and number_format:
        try:
            if is_date_format(number_format) and _MIN_SERIAL_DATE <= float(value) <= _MAX_SERIAL_DATE:
                dt = from_excel(float(value))
                return _format_datetime(dt)
        except (ValueError, OverflowError, TypeError):
            pass

    if isinstance(value, str) and "__xludf" in value:
        extracted = _extract_dummyfunction_fallback(value)
        if extracted is not None:
            return extracted
        if value.startswith(("=IFERROR(__xludf", "{=IFERROR(__xludf")):
            return None

    return value


class RecalculationError(RuntimeError):
    """LibreOffice could not calculate the workbook's formulas."""


def recalculated(xlsx: bytes) -> bytes:
    """The workbook with every formula's value calculated and stored by LibreOffice.

    openpyxl saves formulas without values, so a reader of values (pandas, data_only=True, a grader)
    would see empty cells. Raises RecalculationError when LibreOffice is missing, fails, times out
    (LIBREOFFICE_TIMEOUT seconds, default 30) or writes nothing, so a caller never saves a workbook
    without values. TODAY() and NOW() use the world clock (utils/world_dates.py), and newer functions
    get their `_xlfn.` prefix first (utils/new_functions.py).
    """
    if not shutil.which("soffice"):
        raise RecalculationError("LibreOffice (soffice) is not installed")

    try:
        xlsx = with_prefixes(xlsx)
    except NetworkFunctionError as exc:
        raise RecalculationError(str(exc)) from None
    now = world_now()
    if now is None:
        return _libreoffice_recalculated(xlsx)
    return unpin_dates(_libreoffice_recalculated(pin_dates(xlsx, now)))


# LibreOffice's settings for every calculation: never update a link to another file or a URL when a
# workbook is loaded (Calc's "Update links when opening": 0 always, 1 never, 2 on request), block
# links to untrusted places, and run no macro. A formula can then read nothing outside the workbook.
_SETTINGS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" \
xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse">\
<value>1</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" \
oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" \
oor:op="fuse"><value>true</value></prop></item>
</oor:items>
"""
_profile: Path | None = None


def libreoffice_profile() -> Path:
    """This process's LibreOffice profile, holding `_SETTINGS`: a fresh private folder (mode 0700),
    made once and kept, since calls run one at a time and a new profile takes LibreOffice seconds to set up."""
    global _profile
    if _profile is None or not _profile.is_dir():
        profile = Path(tempfile.mkdtemp(prefix="libreoffice-profile-"))
        (profile / "user").mkdir()
        (profile / "user" / "registrymodifications.xcu").write_text(_SETTINGS, encoding="utf-8")
        _profile = profile
    return _profile


def _libreoffice_recalculated(xlsx: bytes) -> bytes:

    timeout = int(os.getenv("LIBREOFFICE_TIMEOUT", 30))
    with tempfile.TemporaryDirectory() as work:
        source = Path(work, "in", "book.xlsx")
        source.parent.mkdir()
        source.write_bytes(xlsx)
        out_dir = Path(work, "out")
        command = [
            "soffice",
            f"-env:UserInstallation={libreoffice_profile().as_uri()}",
            "--headless",
            "--calc",
            "--convert-to",
            "xlsx",
            "--infilter=Calc MS Excel 2007 XML",
            "--outdir",
            str(out_dir),
            str(source),
        ]
        # Its own process group, so a timeout stops LibreOffice's child processes too.
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            raise RecalculationError(f"LibreOffice took longer than {timeout}s to calculate the formulas") from None

        output = out_dir / source.name
        if process.returncode != 0 or not output.exists():
            logger.warning(
                f"LibreOffice recalculation failed (exit code {process.returncode}): "
                f"stdout={stdout.decode('utf-8', errors='ignore')}, "
                f"stderr={stderr.decode('utf-8', errors='ignore')}"
            )
            raise RecalculationError("LibreOffice could not calculate the formulas")
        return output.read_bytes()


def trim_empty_trailing_data(values: list[list[Any]], formulas_dict: dict[str, str] | None = None) -> list[list[Any]]:
    """Drop trailing empty rows and columns; a row with a formula in `formulas_dict` is kept."""
    if not values:
        return values

    while values:
        row_idx = len(values)  # 1-based row number
        last_row = values[-1]

        if not all(cell is None for cell in last_row):
            break

        if formulas_dict:
            from openpyxl.utils import get_column_letter

            has_formula = False
            for col_idx in range(1, len(last_row) + 1):
                cell_ref = f"{get_column_letter(col_idx)}{row_idx}"
                if cell_ref in formulas_dict:
                    has_formula = True
                    break

            if has_formula:
                break  # Don't remove this row, it has formulas

        values.pop()

    if values:
        max_col = max(max((i for i, cell in enumerate(row) if cell is not None), default=-1) for row in values)
        if max_col >= 0:
            values = [row[: max_col + 1] for row in values]
        else:
            values = []

    return values
