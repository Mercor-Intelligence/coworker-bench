"""read_text_file returns at most 100,000 characters and says when it cut the file."""

from __future__ import annotations

import importlib.util
from pathlib import Path

APP_TOOLS = (
    Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "environment" / "apps" / "filesystem" / "tools"
)


def _text_file_types():
    spec = importlib.util.spec_from_file_location("text_file_types", APP_TOOLS / "text_file_types.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_long_file_is_cut_and_says_so():
    t = _text_file_types()
    limit = t.MAX_TEXT_CHARS
    assert limit == 100_000
    out = t.cut_text("x" * (limit + 1), file_size=250_000)
    assert out.startswith("x" * limit)
    assert out[limit:] == (
        "\n\n[The file is cut here. It is 250,000 bytes; only its first 100,000 characters are shown.]"
    )


def test_a_file_within_the_limit_is_returned_whole():
    t = _text_file_types()
    text = "y" * t.MAX_TEXT_CHARS
    assert t.cut_text(text, file_size=len(text)) == text


def test_read_text_file_reads_through_the_cut():
    source = (APP_TOOLS / "read_text_file.py").read_text()
    assert "raw = f.read(MAX_TEXT_CHARS + 1)" in source and "_cut_text(raw, file_size)" in source
    assert "return f.read()" not in source
