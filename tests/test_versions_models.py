"""Model ids live in versions.py, and nowhere else."""

from __future__ import annotations

import ast
from pathlib import Path

from coworker_bench import versions

SRC = Path(__file__).resolve().parents[1] / "src" / "coworker_bench"

# Changing a default changes what a run measures or how it is graded, so this table changes only on purpose.
PINNED = {
    "AGENT_MODEL": "anthropic/claude-opus-5-5",
    "VCA_MODEL": "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash",
    "JUDGE_MODEL": "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash",
}


def test_pinned_values():
    """AGENT_MODEL, RUN_MODEL, VCA_MODEL and JUDGE_MODEL must be defined in one place, `versions.py`, not
    spread over several files.
    """
    assert {k: getattr(versions, k, None) for k in PINNED} == PINNED


def test_the_profile_is_one_set_of_names():
    for gone in ("HARBOR_JUDGE_MODEL", "HARBOR_VCA_MODEL", "RUN_MODEL"):
        assert not hasattr(versions, gone), gone


def _model_literals(rel: str, text: str) -> list[str]:
    if rel == "grader/claude_code.py":
        tree = ast.parse(text)
        table = next(
            n
            for n in tree.body
            if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "GATEWAY_PRICES" for t in n.targets)
        )
        text = text.replace(ast.get_source_segment(text, table), "")
    return [f"{rel}: {v}" for v in sorted(set(PINNED.values())) if f'"{v}"' in text]


def test_no_model_literal_outside_versions():
    """No model id string may be written outside `versions.py`: not in cli, compiler, coordinator, claude_code
    or the validators.
    """
    allowed = {"versions.py"}
    hits = [
        hit
        for p in SRC.rglob("*.py")
        if (rel := p.relative_to(SRC).as_posix()) not in allowed
        for hit in _model_literals(rel, p.read_text())
    ]
    assert hits == []


def test_a_default_model_in_claude_code_is_caught():
    """claude_code.py must not be exempt as a whole for its price table, so a default model id added there is
    caught.
    """
    text = (SRC / "grader" / "claude_code.py").read_text() + f'\nJUDGE_MODEL = "{versions.JUDGE_MODEL}"\n'
    assert _model_literals("grader/claude_code.py", text) == [f"grader/claude_code.py: {versions.JUDGE_MODEL}"]
