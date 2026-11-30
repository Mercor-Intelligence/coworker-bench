"""Comments and docstrings say what the code does now, not how it compares with an earlier version."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PHRASES = re.compile(
    r"as before\b|as it always did|backward[- ]compatible|compat task\.json|"
    r"keep old behaviou?r|degrades to the\s+old behaviou?r|they always needed|used to have",
    re.IGNORECASE,
)


def _files():
    apps = REPO / "src" / "coworker_bench" / "environment" / "apps"
    for path in sorted((REPO / "src").rglob("*.py")):
        if apps not in path.parents:
            yield path
    for path in sorted((REPO / "tests").rglob("*.py")):
        rel = path.relative_to(REPO / "tests")
        if rel.parts[0] != "apps" and not rel.name.startswith("test_app_kit") and path != Path(__file__):
            yield path


def test_no_history_wording_outside_the_apps():
    found = [
        f"{p.relative_to(REPO)}:{n}: {line.strip()}"
        for p in _files()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if PHRASES.search(line)
    ]
    assert not found, "\n".join(found)


def test_the_litellm_note_names_the_locked_version_and_no_unlisted_model():
    note = (REPO / "src" / "coworker_bench" / "agent" / "utils" / "litellm_patches.py").read_text(encoding="utf-8")
    for lock in ("uv.lock", "runtimes/agent/uv.lock"):
        text = (REPO / lock).read_text(encoding="utf-8")
        version = re.search(r'name = "litellm"\nversion = "([^"]+)"', text).group(1)
        assert f"litellm {version} " in note, (lock, version)
    assert "1.83" not in note
