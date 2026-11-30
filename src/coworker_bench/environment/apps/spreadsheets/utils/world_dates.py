"""TODAY() and NOW() on the world's clock while LibreOffice calculates a workbook.

LibreOffice reads the host clock, so each TODAY() and NOW() in a cell formula or defined name is pinned to the world's date and time as tagged DATE(...)/TIME(...) before calculation, then restored to the original call afterwards.
"""

from __future__ import annotations

import re
import zipfile
from datetime import datetime
from io import BytesIO
from xml.sax.saxutils import escape, unescape

_TODAY_TAG = "world:today"
_NOW_TAG = "world:now"

# A formula in a sheet, or a defined name in the workbook part. A self-closing `<f .../>` (a copy of
# a shared formula) has no text and is skipped, so a match never runs on into the next formula.
_FORMULA_ELEMENT = re.compile(r"(<f\b[^>]*(?<!/)>)(.*?)(</f>)|(<definedName\b[^>]*>)(.*?)(</definedName>)", re.S)
# A quoted string inside a formula ("" is an escaped quote).
_QUOTED = re.compile(r'"(?:[^"]|"")*"')
_CLOCK_CALL = re.compile(r"(?<![A-Za-z0-9_.$])(TODAY|NOW)\(\s*\)", re.I)
_PINNED = re.compile(
    r'\(DATE\(\d+,\d+,\d+\)\+N\("' + _TODAY_TAG + r'"\)\)'
    r'|\(DATE\(\d+,\d+,\d+\)\+TIME\(\d+,\d+,\d+\)\+N\("' + _NOW_TAG + r'"\)\)'
)
_XML_ENTITIES = {"&quot;": '"', "&apos;": "'"}
# The most one part of a workbook may hold, uncompressed, to be read. A larger part is refused as a
# workbook that cannot be read, rather than read whole into memory.
MAX_PART_BYTES = 256 * 1024 * 1024


def read_part(source: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """One part of the workbook, read no further than MAX_PART_BYTES whatever its header says.
    Raises zipfile.BadZipFile, as for any workbook that cannot be read, when the part is larger."""
    if info.file_size > MAX_PART_BYTES:
        raise zipfile.BadZipFile(
            f"{info.filename} is {info.file_size} bytes uncompressed, over the "
            f"{MAX_PART_BYTES}-byte limit for one part of a workbook"
        )
    with source.open(info) as part:
        data = part.read(MAX_PART_BYTES + 1)
    if len(data) > MAX_PART_BYTES:
        raise zipfile.BadZipFile(f"{info.filename} is over the {MAX_PART_BYTES}-byte limit for one part of a workbook")
    return data


def _parts_with_formulas(name: str) -> bool:
    return name == "xl/workbook.xml" or (name.startswith("xl/worksheets/") and name.endswith(".xml"))


def _outside_quotes(formula: str, change) -> str:
    """`formula` with `change` applied to every piece that is not a quoted string."""
    pieces, last = [], 0
    for quoted in _QUOTED.finditer(formula):
        pieces += [change(formula[last : quoted.start()]), quoted.group(0)]
        last = quoted.end()
    pieces.append(change(formula[last:]))
    return "".join(pieces)


def _pin(formula: str, now: datetime) -> str:
    date = f"DATE({now.year},{now.month},{now.day})"
    today = f'({date}+N("{_TODAY_TAG}"))'
    at_now = f'({date}+TIME({now.hour},{now.minute},{now.second})+N("{_NOW_TAG}"))'
    return _outside_quotes(
        formula,
        lambda text: _CLOCK_CALL.sub(lambda m: today if m.group(1).upper() == "TODAY" else at_now, text),
    )


def _unpin(formula: str) -> str:
    return _PINNED.sub(lambda m: "TODAY()" if _TODAY_TAG in m.group(0) else "NOW()", formula)


def rewrite_formulas(xlsx: bytes, change) -> bytes:
    """The workbook with `change` applied to the text of every formula, or the same bytes if none changed."""
    source = zipfile.ZipFile(BytesIO(xlsx))
    out, changed = BytesIO(), False
    with zipfile.ZipFile(out, "w") as target:
        for info in source.infolist():
            data = read_part(source, info)
            if _parts_with_formulas(info.filename):
                text = data.decode("utf-8")

                def element(m: re.Match) -> str:
                    opening, body, closing = (m.group(1), m.group(2), m.group(3)) if m.group(1) else m.group(4, 5, 6)
                    formula = unescape(body, _XML_ENTITIES)
                    new = change(formula)
                    return m.group(0) if new == formula else opening + escape(new) + closing

                new_text = _FORMULA_ELEMENT.sub(element, text)
                if new_text != text:
                    data, changed = new_text.encode("utf-8"), True
            target.writestr(info, data)
    return out.getvalue() if changed else xlsx


def pin_dates(xlsx: bytes, now: datetime) -> bytes:
    """Each TODAY() and NOW() in the workbook's formulas written as `now`'s date and time, tagged."""
    return rewrite_formulas(xlsx, lambda formula: _pin(formula, now))


def unpin_dates(xlsx: bytes) -> bytes:
    """Each tagged date and time turned back into the TODAY() or NOW() it was."""
    return rewrite_formulas(xlsx, _unpin)
