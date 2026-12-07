"""A judge session sees only the grading bundle and the gateway's environment keys."""

from __future__ import annotations

import json
import os
import types
from pathlib import Path

import pytest

from coworker_bench.grader import claude_code, health, judge
from coworker_bench.grader.grade import load_checks
from coworker_bench.grader.run import Run

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"

SECRETS = (
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "FIREWORKS_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "GITHUB_TOKEN",
    "DATABASE_URL",
)
GATEWAY = ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL")


def _options_of(monkeypatch, tmp_path):
    pytest.importorskip("claude_agent_sdk")
    seen = {}

    def fake_blocking(call):
        seen["options"] = call.args[1]
        return claude_code.AgentResult(output={"ok": True}, cost_usd=None)

    monkeypatch.setattr(claude_code, "_blocking", fake_blocking)
    claude_code.run_agent("x", model="claude-opus-5-5", cwd=tmp_path, allowed_tools=[], timeout=10)
    return seen["options"]


def test_a_session_keeps_the_gateway_keys_and_loses_every_other_inherited_one(monkeypatch, tmp_path):
    for key in (*SECRETS, *GATEWAY):
        monkeypatch.setenv(key, f"value-of-{key}")
    options = _options_of(monkeypatch, tmp_path)
    child = {**os.environ, **options.env}
    assert {key for key in (*SECRETS, *GATEWAY) if child[key]} == set(GATEWAY)
    assert child["PATH"] == os.environ["PATH"]
    assert child["CLAUDE_CONFIG_DIR"]


def test_a_session_keeps_its_own_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")  # a judge routed through LiteLLM needs its provider's key to start
    options = _options_of(monkeypatch, tmp_path)
    assert options.env["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"] == "1"


def test_the_grade_judge_runs_inside_the_work_root(monkeypatch, tmp_path):
    seen = {}

    def run_agent(*args, **kw):
        seen.update(kw)
        return types.SimpleNamespace(error=None, output={"judgements": []})

    monkeypatch.setattr(judge, "run_agent", run_agent)
    judge._run_claude("brief", tmp_path / "report.json", model="m", timeout=5, work_root=tmp_path)
    root = tmp_path.resolve()
    assert Path(seen["cwd"]).resolve().is_relative_to(root)
    assert all(Path(d).resolve().is_relative_to(root) for d in seen["add_dirs"])


def test_the_coworker_judge_runs_inside_its_work_root(monkeypatch, tmp_path):
    seen = {}

    def run_agent(*args, **kw):
        seen.update(kw)
        return types.SimpleNamespace(error=None, output={}, cost_usd=None)

    monkeypatch.setattr(claude_code, "run_agent", run_agent)
    health.claude_rules_judge(Run({}), work_root=tmp_path)("listing")
    root = tmp_path.resolve()
    assert Path(seen["cwd"]).resolve().is_relative_to(root)
    assert all(Path(d).resolve().is_relative_to(root) for d in seen.get("add_dirs", ()))


def test_a_relative_work_root_is_named_by_absolute_paths_in_the_brief(monkeypatch, tmp_path):
    pytest.importorskip("claude_agent_sdk")
    monkeypatch.setenv("FIREWORKS_API_KEY", "x")
    seen = {}

    def fake_blocking(call):
        seen.update(prompt=call.args[0], cwd=call.args[1].cwd)
        return claude_code.AgentResult(output={"judgements": []}, cost_usd=None)

    monkeypatch.setattr(claude_code, "_blocking", fake_blocking)
    monkeypatch.chdir(tmp_path)
    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    checks = load_checks(manifest)
    judge.ask(checks, judge.world_summary(manifest, Run({}), {}), Run({}), {}, work_root=Path("bundle"))
    root = (tmp_path / "bundle").resolve()
    head = seen["prompt"].split("=== THE CLAIMS")[0]
    for path in ("world.md", "snapshot", "seed", "work.g0-v0"):
        assert str(root / path) in head
    assert Path(seen["cwd"]).is_relative_to(root)


def test_a_relative_work_root_reaches_the_coworker_judge_as_an_absolute_path(monkeypatch, tmp_path):
    seen = {}

    def run_agent(prompt, **kw):
        seen.update(prompt=prompt, **kw)
        return types.SimpleNamespace(error=None, output={}, cost_usd=None)

    monkeypatch.setattr(claude_code, "run_agent", run_agent)
    monkeypatch.chdir(tmp_path)
    health.claude_rules_judge(Run({}), work_root=Path("bundle"))("listing")
    root = (tmp_path / "bundle").resolve()
    # The session runs from a fresh folder inside the bundle, beside the snapshot, and may read the bundle.
    assert Path(seen["cwd"]).parent == root and Path(seen["cwd"]).is_absolute()
    assert seen["add_dirs"] == [root]
    assert str(root / "snapshot") in seen["prompt"]
