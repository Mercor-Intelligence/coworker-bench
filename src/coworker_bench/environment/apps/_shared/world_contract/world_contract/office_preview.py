"""Office-file text extraction: one dependency-free OOXML walk over .pptx, .xlsx and .docx.

The mail app and `check` both read Office files through it, so the text the agent is served and the text the task checks read cannot differ.
"""

from __future__ import annotations

import io
import re
import zipfile
import zlib
from pathlib import PurePosixPath
from xml.etree import ElementTree

_PREVIEW_MEMBER_CAP = 8 * 1024 * 1024  # one decompressed XML part
_PREVIEW_TEXT_CAP = 200_000  # total characters returned
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _zip_xml(zf: zipfile.ZipFile, name: str) -> ElementTree.Element | None:
    try:
        if zf.getinfo(name).file_size > _PREVIEW_MEMBER_CAP:
            return None
        # Read no further than the cap even when the part's header gives a smaller size than it holds.
        with zf.open(name) as part:
            data = part.read(_PREVIEW_MEMBER_CAP + 1)
        if len(data) > _PREVIEW_MEMBER_CAP:
            return None
        return ElementTree.fromstring(data)
    except (KeyError, ElementTree.ParseError, OSError, zipfile.BadZipFile, zlib.error):
        return None


def _pptx_preview(zf: zipfile.ZipFile) -> dict:
    names = sorted(
        (n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
        key=lambda n: int(re.search(r"\d+", n).group()),
    )
    slides, used = [], 0
    for i, n in enumerate(names[:60], 1):
        root = _zip_xml(zf, n)
        if root is None:
            continue
        texts = []
        for p in root.iter(_A + "p"):  # one <a:p> paragraph = one display line
            line = "".join(t.text or "" for t in p.iter(_A + "t")).strip()
            if line:
                texts.append(line)
                used += len(line)
        slides.append({"index": i, "texts": texts})
        if used > _PREVIEW_TEXT_CAP:
            break
    return {"kind": "slides", "slides": slides, "truncated": used > _PREVIEW_TEXT_CAP}


def _col_idx(ref: str) -> int:
    n = 0
    for ch in ref:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _xlsx_preview(zf: zipfile.ZipFile) -> dict:
    shared, root = [], _zip_xml(zf, "xl/sharedStrings.xml")
    if root is not None:
        shared = ["".join(t.text or "" for t in si.iter(_S + "t")) for si in root.iter(_S + "si")]
    rels_root = _zip_xml(zf, "xl/_rels/workbook.xml.rels")
    rels = (
        {r.get("Id"): r.get("Target") for r in rels_root.iter(_REL + "Relationship")} if rels_root is not None else {}
    )
    wb = _zip_xml(zf, "xl/workbook.xml")
    sheets, used = [], 0
    for sh in wb.iter(_S + "sheet") if wb is not None else ():
        target = (rels.get(sh.get(_RID + "id")) or "").lstrip("/")
        sroot = _zip_xml(zf, target if target.startswith("xl/") else "xl/" + target)
        if sroot is None:
            continue
        rows, cut = [], False
        for r in sroot.iter(_S + "row"):
            if len(rows) >= 200 or used > _PREVIEW_TEXT_CAP:
                cut = True
                break
            cells = {}
            for c in r.iter(_S + "c"):
                m = re.match(r"[A-Z]+", c.get("r") or "")
                idx = _col_idx(m.group()) if m else len(cells)
                if idx >= 40:  # column cap
                    cut = True
                    continue
                t, v, f = c.get("t"), c.find(_S + "v"), c.find(_S + "f")
                if t == "s" and v is not None and (v.text or "").isdigit():
                    si = int(v.text)
                    val = shared[si] if si < len(shared) else ""
                elif t == "inlineStr":
                    val = "".join(tt.text or "" for tt in c.iter(_S + "t"))
                elif v is not None and (v.text or "") != "":
                    val = v.text or ""
                elif f is not None:
                    # The emptiness test above, not `is not None`, is what makes `<v/>` and an
                    # absent `<v>` read the same: openpyxl empties every cached formula value on
                    # save, and it is the only xlsx library in the sandbox.
                    val = "=" + (f.text or "")
                else:
                    val = ""
                cells[idx] = val
                used += len(val)
            width = max(cells) + 1 if cells else 0
            rows.append([cells.get(i, "") for i in range(width)])
        while rows and not any(rows[-1]):
            rows.pop()
        sheets.append({"name": sh.get("name") or f"sheet{len(sheets) + 1}", "rows": rows, "truncated": cut})
        if len(sheets) >= 10 or used > _PREVIEW_TEXT_CAP:
            break
    return {"kind": "sheet", "sheets": sheets}


def _docx_preview(zf: zipfile.ZipFile) -> dict:
    root = _zip_xml(zf, "word/document.xml")
    paras, used = [], 0
    for p in root.iter(_W + "p") if root is not None else ():
        line = "".join(t.text or "" for t in p.iter(_W + "t")).strip()
        if line:
            paras.append(line)
            used += len(line)
        if len(paras) >= 800 or used > _PREVIEW_TEXT_CAP:
            break
    return {"kind": "doc", "paragraphs": paras, "truncated": used > _PREVIEW_TEXT_CAP}


_OFFICE_PREVIEW = {".pptx": _pptx_preview, ".xlsx": _xlsx_preview, ".docx": _docx_preview}


def office_preview_from_bytes(filename: str, data: bytes) -> dict | None:
    """Structured preview dict for office ``data`` keyed by ``filename``'s suffix, or
    None for unknown / non-office / unparseable input."""
    make = _OFFICE_PREVIEW.get(PurePosixPath(filename).suffix.lower())
    if not make:
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return make(zf)
    except (zipfile.BadZipFile, OSError):
        return None


def office_text_from_bytes(filename: str, data: bytes) -> str | None:
    """Flatten an office file's structure to capped, readable TEXT (the rendition a
    reader skims), or None when ``filename`` is not a supported office format."""
    prev = office_preview_from_bytes(filename, data)
    if prev is None:
        return None
    kind = prev.get("kind")
    lines: list[str] = []
    if kind == "slides":
        for s in prev.get("slides", []):
            lines.append(f"--- Slide {s['index']} ---")
            lines.extend(s.get("texts", []))
            lines.append("")
        if prev.get("truncated"):
            lines.append("[rendition truncated]")
    elif kind == "sheet":
        for sh in prev.get("sheets", []):
            lines.append(f"--- Sheet: {sh['name']} ---")
            for row in sh.get("rows", []):
                lines.append("\t".join("" if c is None else str(c) for c in row))
            if sh.get("truncated"):
                lines.append("[sheet truncated]")
            lines.append("")
    elif kind == "doc":
        lines.extend(prev.get("paragraphs", []))
        if prev.get("truncated"):
            lines.append("[rendition truncated]")
    else:
        return None
    text = "\n".join(lines).strip()
    return text or None
