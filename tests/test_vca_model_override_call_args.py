"""`CB_VCA_MODEL` and `CB_VCA_REASONING_EFFORT` restamp the staged coordinator config at boot:"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.compiler.coordinator import build_coordinator_state
from coworker_bench.environment import boot
from coworker_bench.environment.utils.coworker_model import vca_effort
from coworker_bench.task.model import Task

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe" / "task.manifest.json"
OTHER_MODEL = "openai/gpt-x"


def world_dir(tmp_path: Path, vca_run: dict | None = None) -> Path:
    """A scratch world whose coordinator config the compiler wrote."""
    world = tmp_path / "world"
    build_coordinator_state(Task.model_validate_json(PROBE.read_text()), world, vca_run)
    return world


def harnesses(staged: Path) -> list[dict]:
    cfg = json.loads((staged / "config" / "config.json").read_text())
    return [a["vca_harness_config"] for a in cfg["agents"].values()]


def test_an_unset_effort_sends_the_providers_own(monkeypatch):
    monkeypatch.delenv("CB_VCA_REASONING_EFFORT", raising=False)
    assert vca_effort() == "default"


def test_the_effort_is_normalized(monkeypatch):
    monkeypatch.setenv("CB_VCA_REASONING_EFFORT", "  HIGH ")
    assert vca_effort() == "high"


def test_an_effort_the_model_cannot_take_fails_before_boot(monkeypatch):
    monkeypatch.setenv("CB_VCA_REASONING_EFFORT", "thinking")
    with pytest.raises(ValueError, match="CB_VCA_REASONING_EFFORT"):
        vca_effort()


def test_the_effort_applies_to_any_coworker_model(tmp_path, monkeypatch):
    monkeypatch.setenv("CB_VCA_MODEL", OTHER_MODEL)
    monkeypatch.setenv("CB_VCA_REASONING_EFFORT", "low")
    staged = boot._coordinator_state(world_dir(tmp_path), tmp_path / "staged")
    for h in harnesses(staged):
        assert h["orchestrator_model"] == OTHER_MODEL
        assert h["orchestrator_extra_args"] == {"reasoning_effort": "low"}


def test_a_run_effort_wins_over_a_task_authored_call_arg(tmp_path, monkeypatch):
    monkeypatch.setenv("CB_VCA_REASONING_EFFORT", "none")
    world = world_dir(tmp_path, {"extraArgs": {"reasoning_effort": "low", "temperature": "0.5"}})
    staged = boot._coordinator_state(world, tmp_path / "staged")
    for h in harnesses(staged):
        assert h["orchestrator_extra_args"] == {"reasoning_effort": "none", "temperature": "0.5"}


def test_the_default_effort_drops_an_authored_reasoning_effort(tmp_path, monkeypatch):
    monkeypatch.setenv("CB_VCA_REASONING_EFFORT", "default")
    world = world_dir(tmp_path, {"extraArgs": {"reasoning_effort": "low", "temperature": "0.5"}})
    staged = boot._coordinator_state(world, tmp_path / "staged")
    for h in harnesses(staged):
        assert h["orchestrator_extra_args"] == {"temperature": "0.5"}


def test_an_unset_effort_with_nothing_authored_needs_no_staging(tmp_path, monkeypatch):
    monkeypatch.delenv("CB_VCA_REASONING_EFFORT", raising=False)
    world = world_dir(tmp_path)
    assert boot._coordinator_state(world, tmp_path / "staged") == world / "coordinator_state"
