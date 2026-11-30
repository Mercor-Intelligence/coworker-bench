"""The Harbor package's task.toml must parse whatever text the brief and the manifest carry."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from coworker_bench.harbor import package
from coworker_bench.harbor.package import render_package

TRICKY = [
    "plain ascii",
    "Zoë Ångström <zoe@corp.com>",
    "Launch lead \U0001f680 and \U0001f9ea",
    'she said "ship it"',
    r"C:\Users\mira\notes and \u0041 left as text",
    "line one\nline two\r\nline three",
    "tab\there, bell\x07, nul\x00, escape\x1b, delete\x7f, form feed\x0c, backspace\x08",
    "trailing backslash \\",
    "",
]


def _package(tmp_path: Path, brief: str, family: str | None = None, snapshot: str = "pinned") -> dict:
    task = tmp_path / "sample"
    build = task / "build"
    (build / "seed_filesystem").mkdir(parents=True, exist_ok=True)
    (build / "agent_config.json").write_text(json.dumps({"agent_config_values": {"max_steps": 20, "timeout": 3600}}))
    (build / "initial_messages.json").write_text(json.dumps([{"role": "user", "content": "kick"}]))
    (task / "task.manifest.json").write_text("{}")
    dump = {"title": brief, **({"family": family} if family is not None else {})}
    model = SimpleNamespace(goldExecution=None, model_dump=lambda **kw: dump)
    with patch.object(package, "load_manifest", return_value=model):
        pkg = render_package(task, tmp_path / "out", snapshot=snapshot)
    return tomllib.loads((pkg.out_dir / "task.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("text", TRICKY)
def test_toml_string_round_trips(text):
    assert tomllib.loads(f"v = {package.toml_string(text)}")["v"] == text


def test_emoji_brief_parses(tmp_path):
    """A brief with an emoji must parse, without tomllib.TOMLDecodeError ("Escaped character is not a Unicode
    scalar value").
    """
    toml = _package(tmp_path, "Kick-start\nPosition: Launch lead \U0001f680")
    assert toml["task"]["description"] == "Kick-start\nPosition: Launch lead \U0001f680"


def test_accented_brief_parses(tmp_path):
    toml = _package(tmp_path, "Kick-start\nIdentity: Zoë Ångström <zoe@corp.com>")
    assert toml["task"]["description"] == "Kick-start\nIdentity: Zoë Ångström <zoe@corp.com>"


def test_category_is_quoted(tmp_path):
    toml = _package(tmp_path, "brief")
    assert toml["metadata"]["category"] == "living-world"
    assert toml["task"]["keywords"].count("living-world") == 1


def test_snapshot_label_is_quoted_and_line_breaks_are_refused(tmp_path):
    assert _package(tmp_path, "brief", snapshot='v1 "rc"')["metadata"]["coworker_bench_snapshot"] == 'v1 "rc"'
    with pytest.raises(package.PackageError, match="snapshot"):
        _package(tmp_path, "brief", snapshot="v1\n[evil]")


def test_description_is_the_task_title_not_the_opening_text(tmp_path):
    task = tmp_path / "sample"
    build = task / "build"
    (build / "seed_filesystem").mkdir(parents=True)
    (build / "agent_config.json").write_text(json.dumps({"agent_config_values": {"max_steps": 20, "timeout": 3600}}))
    text = "  You hold the print desk.\n\nRead `handbook.md` first.\n" * 40
    (build / "initial_messages.json").write_text(json.dumps([{"role": "user", "content": text}]))
    (task / "task.manifest.json").write_text("{}")
    model = SimpleNamespace(goldExecution=None, model_dump=lambda **kw: {"title": "Print desk: tell the press room"})
    with patch.object(package, "load_manifest", return_value=model):
        pkg = render_package(task, tmp_path / "out", snapshot="pinned")
    assert (
        tomllib.loads((pkg.out_dir / "task.toml").read_text(encoding="utf-8"))["task"]["description"]
        == "Print desk: tell the press room"
    )
    assert (pkg.out_dir / "instruction.md").read_text(encoding="utf-8") == text
