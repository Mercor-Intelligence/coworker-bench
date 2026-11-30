"""Preflight probes the judge and coworker models a run will really call."""

from __future__ import annotations

from pathlib import Path

import pytest

from coworker_bench.environment.utils.coworker_model import VCA_MODEL_ENV, vca_model_override
from coworker_bench.grader import claude_code
from coworker_bench.harbor import preflight
from coworker_bench.versions import JUDGE_MODEL, VCA_MODEL

SRC = Path(__file__).resolve().parents[1] / "src" / "coworker_bench"


@pytest.mark.parametrize("value", [None, "", "   ", "claude-opus-5-5", " other-model "])
def test_the_judge_probe_names_the_model_the_grade_runs(monkeypatch, value):
    monkeypatch.delenv("CB_JUDGE_MODEL", raising=False)
    if value is not None:
        monkeypatch.setenv("CB_JUDGE_MODEL", value)
    assert preflight._judge_model() == claude_code.judge_model(JUDGE_MODEL)


@pytest.mark.parametrize("value", [None, "", "   ", "anthropic/claude-haiku-test", " m "])
def test_the_coworker_probe_names_the_model_the_world_runs(monkeypatch, value):
    monkeypatch.delenv(VCA_MODEL_ENV, raising=False)
    if value is not None:
        monkeypatch.setenv(VCA_MODEL_ENV, value)
    assert preflight._vca_model() == (vca_model_override() or VCA_MODEL)


def test_the_world_boot_reads_the_same_setting():
    boot = (SRC / "environment" / "boot.py").read_text(encoding="utf-8")
    assert "vca_model_override()" in boot
    assert '"CB_VCA_MODEL"' not in boot
