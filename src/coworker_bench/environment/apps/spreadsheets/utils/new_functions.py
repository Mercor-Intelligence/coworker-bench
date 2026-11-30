"""Excel functions added after Excel 2007, written with the `_xlfn.` / `_xlws.` prefix the xlsx format stores.

A formula saved without the prefix is #NAME? in LibreOffice. `with_prefixes` adds it before calculation and `natural_formula` strips it for callers.
WEBSERVICE and IMAGE fetch a URL, so they are never prefixed and stay #NAME?; a workbook that still calls one with a prefix is refused (`network_calls`).
"""

from __future__ import annotations

import re
import zipfile
from io import BytesIO
from xml.etree import ElementTree

from utils.world_dates import read_part, rewrite_formulas

_XLWS = {"FILTER", "PY", "SORT"}

NEW_FUNCTIONS = frozenset(
    {
        "ACOT",
        "ACOTH",
        "AGGREGATE",
        "ANCHORARRAY",
        "ARABIC",
        "ARRAYTOTEXT",
        "BASE",
        "BETA.DIST",
        "BETA.INV",
        "BINOM.DIST",
        "BINOM.DIST.RANGE",
        "BINOM.INV",
        "BITAND",
        "BITLSHIFT",
        "BITOR",
        "BITRSHIFT",
        "BITXOR",
        "BYCOL",
        "BYROW",
        "CEILING.MATH",
        "CEILING.PRECISE",
        "CHISQ.DIST",
        "CHISQ.DIST.RT",
        "CHISQ.INV",
        "CHISQ.INV.RT",
        "CHISQ.TEST",
        "CHOOSECOLS",
        "CHOOSEROWS",
        "COMBINA",
        "CONCAT",
        "CONFIDENCE.NORM",
        "CONFIDENCE.T",
        "COT",
        "COTH",
        "COVARIANCE.P",
        "COVARIANCE.S",
        "CSC",
        "CSCH",
        "DAYS",
        "DECIMAL",
        "DROP",
        "ERF.PRECISE",
        "ERFC.PRECISE",
        "EXPAND",
        "EXPON.DIST",
        "F.DIST",
        "F.DIST.RT",
        "F.INV",
        "F.INV.RT",
        "F.TEST",
        "FIELDVALUE",
        "FILTER",
        "FILTERXML",
        "FLOOR.MATH",
        "FLOOR.PRECISE",
        "FORECAST.ETS",
        "FORECAST.ETS.CONFINT",
        "FORECAST.ETS.SEASONALITY",
        "FORECAST.ETS.STAT",
        "FORECAST.LINEAR",
        "FORMULATEXT",
        "GAMMA",
        "GAMMA.DIST",
        "GAMMA.INV",
        "GAMMALN.PRECISE",
        "GAUSS",
        "HSTACK",
        "HYPGEOM.DIST",
        "IFNA",
        "IFS",
        "IMCOSH",
        "IMCOT",
        "IMCSC",
        "IMCSCH",
        "IMSEC",
        "IMSECH",
        "IMSINH",
        "IMTAN",
        "ISFORMULA",
        "ISOMITTED",
        "ISOWEEKNUM",
        "LAMBDA",
        "LET",
        "LOGNORM.DIST",
        "LOGNORM.INV",
        "MAKEARRAY",
        "MAP",
        "MAXIFS",
        "MINIFS",
        "MODE.MULT",
        "MODE.SNGL",
        "MUNIT",
        "NEGBINOM.DIST",
        "NORM.DIST",
        "NORM.INV",
        "NORM.S.DIST",
        "NORM.S.INV",
        "NUMBERVALUE",
        "PDURATION",
        "PERCENTILE.EXC",
        "PERCENTILE.INC",
        "PERCENTRANK.EXC",
        "PERCENTRANK.INC",
        "PERMUTATIONA",
        "PHI",
        "POISSON.DIST",
        "PQSOURCE",
        "PY",
        "PYTHON_STR",
        "PYTHON_TYPE",
        "PYTHON_TYPENAME",
        "QUARTILE.EXC",
        "QUARTILE.INC",
        "QUERYSTRING",
        "RANDARRAY",
        "RANK.AVG",
        "RANK.EQ",
        "REDUCE",
        "REGEXEXTRACT",
        "REGEXREPLACE",
        "REGEXTEST",
        "RRI",
        "SCAN",
        "SEC",
        "SECH",
        "SEQUENCE",
        "SHEET",
        "SHEETS",
        "SINGLE",
        "SKEW.P",
        "SORT",
        "SORTBY",
        "STDEV.P",
        "STDEV.S",
        "SWITCH",
        "T.DIST",
        "T.DIST.2T",
        "T.DIST.RT",
        "T.INV",
        "T.INV.2T",
        "T.TEST",
        "TAKE",
        "TEXTAFTER",
        "TEXTBEFORE",
        "TEXTJOIN",
        "TEXTSPLIT",
        "TOCOL",
        "TOROW",
        "UNICHAR",
        "UNICODE",
        "UNIQUE",
        "VALUETOTEXT",
        "VAR.P",
        "VAR.S",
        "VSTACK",
        "WEIBULL.DIST",
        "WRAPCOLS",
        "WRAPROWS",
        "XLOOKUP",
        "XMATCH",
        "XOR",
        "Z.TEST",
    }
)

# A quoted string ("" is an escaped quote) or a quoted sheet name ('' is an escaped apostrophe).
_QUOTED = re.compile(r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'')
# A function name not already part of a longer name or prefix, followed by its opening bracket.
_CALL = re.compile(
    r"(?<![\w.$])(" + "|".join(re.escape(n) for n in sorted(NEW_FUNCTIONS, key=len, reverse=True)) + r")(?=\()",
    re.I,
)
# A function that fetches a URL, and one the xlsx format stores without a prefix.
NETWORK_FUNCTIONS = frozenset({"WEBSERVICE", "IMAGE"})
UNPREFIXED_FUNCTIONS = frozenset({"NETWORKDAYS.INTL", "WORKDAY.INTL", "ISO.CEILING", "ECMA.CEILING"})
# Any prefix the caller wrote on either kind.
_UNPREFIXED = re.compile(
    r"(?<![\w.$])(?:_xlfn\.|_xlws\.)+(?=(?:"
    + "|".join(re.escape(n) for n in sorted(NETWORK_FUNCTIONS | UNPREFIXED_FUNCTIONS))
    + r")\()",
    re.I,
)
_PREFIX = re.compile(r"(?<![\w.$])(?:_xlfn\.|_xlws\.|_xlpm\.)+", re.I)
# A prefixed call of a function that fetches a URL, the way LibreOffice would calculate it.
_NETWORK_CALL = re.compile(r"(?:_xlfn\.|_xlws\.)+\s*(?:" + "|".join(sorted(NETWORK_FUNCTIONS)) + r")\s*\(", re.I)
# The elements that hold formula text: a cell's formula and a defined name.
_FORMULA_TAGS = frozenset({"f", "definedName"})


class NetworkFunctionError(ValueError):
    """The workbook still calls a function that fetches a URL."""


def _outside_quotes(formula: str, change) -> str:
    pieces, last = [], 0
    for quoted in _QUOTED.finditer(formula):
        pieces += [change(formula[last : quoted.start()]), quoted.group(0)]
        last = quoted.end()
    pieces.append(change(formula[last:]))
    return "".join(pieces)


def _prefixed(match: re.Match) -> str:
    name = match.group(1).upper()
    return ("_xlfn._xlws." if name in _XLWS else "_xlfn.") + name


def stored_formula(formula: str) -> str:
    """`formula` with each newer function written with the prefix the xlsx format needs."""
    return _outside_quotes(formula, lambda text: _CALL.sub(_prefixed, _UNPREFIXED.sub("", text)))


def natural_formula(formula: str) -> str:
    """`formula` as Excel shows it: without the xlsx format's `_xlfn.`, `_xlws.` and `_xlpm.` prefixes."""
    return _outside_quotes(formula, lambda text: _PREFIX.sub("", text))


def network_calls(xlsx: bytes) -> list[str]:
    """The parts of the workbook with a formula that calls WEBSERVICE or IMAGE with its prefix.

    Every XML part is read, whatever its name, with an XML parser, so the formula text is what
    LibreOffice reads: character references and CDATA decoded, `<f>` in any namespace. A part that
    is not well-formed XML is skipped: LibreOffice cannot read it either."""
    found = []
    with zipfile.ZipFile(BytesIO(xlsx)) as book:
        for info in book.infolist():
            if not info.filename.lower().endswith(".xml"):
                continue
            try:
                root = ElementTree.fromstring(read_part(book, info))
            except ElementTree.ParseError:
                continue
            for element in root.iter():
                if not isinstance(element.tag, str) or element.tag.rsplit("}", 1)[-1] not in _FORMULA_TAGS:
                    continue
                calls = []
                _outside_quotes(element.text or "", lambda text: calls.extend(_NETWORK_CALL.findall(text)) or text)  # noqa: B023 - called right here
                if calls:
                    found.append(info.filename)
                    break
    return found


def with_prefixes(xlsx: bytes) -> bytes:
    """The workbook with each newer function in its formulas written with its prefix.

    Raises NetworkFunctionError when a formula still calls WEBSERVICE or IMAGE with its prefix."""
    xlsx = rewrite_formulas(xlsx, stored_formula)
    if parts := network_calls(xlsx):
        raise NetworkFunctionError(
            f"a formula in {', '.join(parts)} calls WEBSERVICE or IMAGE, which fetch a URL and are not calculated here"
        )
    return xlsx
