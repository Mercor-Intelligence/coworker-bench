"""A file is never read whole into memory past a cap, so an agent cannot make its own run ungradeable by
writing one huge, highly compressible file.
"""

from __future__ import annotations

import io
import tarfile
import zipfile

from coworker_bench.environment.apps._shared.world_contract.world_contract import office_preview
from coworker_bench.grader import run


def snapshot(tmp_path, files: dict[str, bytes]):
    path = tmp_path / "final_snapshot.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, raw in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return path


def test_a_snapshot_member_over_the_cap_is_left_out_and_named(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(run, "MAX_MEMBER_BYTES", 1000)
    path = snapshot(tmp_path, {"filesystem/huge.bin": b"\0" * 1001, "filesystem/report.md": b"ok"})
    assert run.read_members(path) == {"filesystem/report.md": b"ok"}
    assert "filesystem/huge.bin" in capsys.readouterr().err


def test_the_cap_is_generous():
    assert run.MAX_MEMBER_BYTES >= 256 * 1024 * 1024


def docx(text: str) -> bytes:
    body = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", body)
    return out.getvalue()


def test_an_office_part_over_the_cap_is_skipped(monkeypatch):
    raw = docx("hello " * 100)
    assert "hello" in office_preview.office_text_from_bytes("a.docx", raw)
    monkeypatch.setattr(office_preview, "_PREVIEW_MEMBER_CAP", 100)
    assert "hello" not in (office_preview.office_text_from_bytes("a.docx", raw) or "")


def test_an_office_part_whose_header_understates_its_size_is_read_no_further_than_the_cap(monkeypatch):
    raw = bytearray(docx("hello " * 10_000))
    # Rewrite the uncompressed size in both the local header and the central directory to 10 bytes.
    with zipfile.ZipFile(io.BytesIO(bytes(raw))) as z:
        real = z.getinfo("word/document.xml").file_size
    raw = bytes(raw).replace(real.to_bytes(4, "little"), (10).to_bytes(4, "little"))
    reads = []
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert z.getinfo("word/document.xml").file_size == 10
        original = z.open

        def tracking_open(name, *a, **k):
            part = original(name, *a, **k)
            read = part.read
            part.read = lambda n=-1: reads.append(n) or read(n)
            return part

        z.open = tracking_open
        assert office_preview._zip_xml(z, "word/document.xml") is None
    assert reads and all(0 < n <= office_preview._PREVIEW_MEMBER_CAP + 1 for n in reads)
    assert office_preview.office_text_from_bytes("a.docx", raw) in (None, "")
