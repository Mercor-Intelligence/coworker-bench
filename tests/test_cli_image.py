"""`cb image ...` must accept every option `harbor/build.py` accepts and pass it through."""

from __future__ import annotations

import argparse

import pytest

from coworker_bench.cli import main as cli
from coworker_bench.harbor import build


@pytest.fixture
def recorded(monkeypatch, tmp_path):
    """Stand in for staging and docker so the commands run without building anything."""
    calls: dict = {}

    def fake_stage(repo, ctx):
        return tmp_path

    def fake_build(ctx, tag, **kw):
        calls["build"] = {"tag": tag, **kw}
        return 0

    def fake_push(tag):
        calls["push"] = tag
        return 0

    monkeypatch.setattr(build, "stage_base_context", fake_stage)
    monkeypatch.setattr(build, "build_base", fake_build)
    monkeypatch.setattr(build, "push_image", fake_push)
    return calls


def test_image_build_passes_platform(recorded):
    rc = cli.main(["image", "build", "--platform", "linux/arm64", "--tag", "x:y", "--substrate", "s:t", "--push"])
    assert rc == 0
    assert recorded["build"] == {"tag": "x:y", "substrate": "s:t", "platform": "linux/arm64", "judge": False}
    assert recorded["push"] == "x:y"


def test_image_build_defaults_match_build_py(recorded):
    assert cli.main(["image", "build"]) == 0
    from_cli = dict(recorded["build"])
    assert build.main(["image"]) == 0
    assert recorded["build"] == from_cli
    assert from_cli["platform"] is None


def _options(parser: argparse.ArgumentParser) -> set[str]:
    return {s for a in parser._actions for s in a.option_strings}


def _verb(parser: argparse.ArgumentParser, *path: str) -> argparse.ArgumentParser:
    for name in path:
        sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        parser = sub.choices[name]
    return parser


def test_cli_offers_every_build_py_option():
    """The CLI's own copy of the option list must include every build.py option, --platform among them."""
    build_parser = argparse.ArgumentParser()
    sub = build_parser.add_subparsers()
    build.add_image_options(sub.add_parser("image"))
    build.add_contents_options(sub.add_parser("contents"))
    cli_parser = cli.parser()
    assert _options(_verb(build_parser, "image")) <= _options(_verb(cli_parser, "image", "build"))
    assert _options(_verb(build_parser, "contents")) <= _options(_verb(cli_parser, "image", "contents"))


@pytest.mark.parametrize(
    "target, tag", [("base", "coworker-bench-base:local"), ("grader", "coworker-bench-grader:local")]
)
def test_push_without_a_tag_pushes_the_tag_that_was_built(recorded, target, tag):
    assert cli.main(["image", "build", "--target", target, "--push"]) == 0
    assert recorded["build"]["tag"] == tag
    assert recorded["push"] == tag


def test_push_with_a_tag_pushes_that_tag(recorded):
    assert cli.main(["image", "build", "--target", "grader", "--tag", "reg.example/g:1", "--push"]) == 0
    assert recorded["push"] == "reg.example/g:1"
