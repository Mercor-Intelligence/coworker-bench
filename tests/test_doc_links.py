"""The documentation link check reads tracked Markdown paths containing spaces."""

import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github" / "scripts" / "check_doc_links.py"


@pytest.mark.parametrize(
    "text, expected", [("plain text", []), ("[missing](absent.md)", [("notes with spaces.md", "absent.md")])]
)
def test_links_are_checked_in_a_file_with_spaces(tmp_path, monkeypatch, text, expected):
    checker = runpy.run_path(str(SCRIPT))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "notes with spaces.md").write_text(text)
    monkeypatch.setattr(checker["subprocess"], "run", lambda *a, **k: SimpleNamespace(stdout="notes with spaces.md\n"))
    assert checker["broken_links"]() == expected


def test_an_empty_markdown_listing_has_no_broken_links(monkeypatch):
    checker = runpy.run_path(str(SCRIPT))
    monkeypatch.setattr(checker["subprocess"], "run", lambda *a, **k: SimpleNamespace(stdout=""))
    assert checker["broken_links"]() == []
