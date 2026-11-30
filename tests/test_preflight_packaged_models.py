"""Preflight probes the coworkers' and the judge's models a package was built for."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from coworker_bench.compiler import compile_task
from coworker_bench.harbor import preflight
from coworker_bench.harbor.package import render_package
from coworker_bench.versions import JUDGE_MODEL, VCA_MODEL

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "first-task"

OTHER = "openai/test-model"  # any model on a provider the defaults do not use
AGENT = "anthropic/agent-under-test"


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    root = tmp_path_factory.mktemp("packaged-models")
    task = root / "first-task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    compile_task(task, validate_gold=False)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("CB_VCA_MODEL", OTHER)
        mp.setenv("CB_JUDGE_MODEL", OTHER)
        return render_package(task, root / "pk", snapshot="pinned").out_dir


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for name in (
        "CB_VCA_MODEL",
        "CB_JUDGE_MODEL",
        "LITELLM_PROXY_API_BASE",
        "LITELLM_PROXY_API_KEY",
        "ANTHROPIC_BASE_URL",
        "FIREWORKS_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.setenv(name, "test-key")

    async def no_containers(checks, images, effort="default"):  # no docker: every probe answers
        return [preflight.ModelCheck(role, model, None, 0.0) for role, model, _ in checks]

    monkeypatch.setattr(preflight, "_gather", no_containers)


def test_the_package_records_the_models_it_was_built_for(package):
    assert preflight._packaged_models(package) == {"coworkers": OTHER, "judge": OTHER}
    # every provider's variables are declared either way, resolved at run time
    assert "FIREWORKS_API_KEY" in (package / "environment" / "docker-compose.yaml").read_text()


def test_run_probes_the_packaged_models_and_passes(package):
    checks = {c.role: c for c in preflight.check_models(AGENT, package=package)}
    assert checks["coworkers"].model == OTHER
    assert checks["judge"].model == OTHER
    assert all(c.error is None for c in checks.values()), checks


def test_a_model_set_at_run_time_still_wins(package, monkeypatch):
    monkeypatch.setenv("CB_VCA_MODEL", VCA_MODEL)
    monkeypatch.setenv("FIREWORKS_API_KEY", "test-key")
    checks = {c.role: c for c in preflight.check_models(AGENT, package=package)}
    assert checks["coworkers"].model == VCA_MODEL
    # every provider's variables are declared, so a run-time model keeps its key
    assert checks["coworkers"].error is None


def test_without_a_package_the_defaults_are_probed():
    checks = {c.role: c for c in preflight.check_models(AGENT)}
    assert checks["coworkers"].model == VCA_MODEL
    assert checks["judge"].model == JUDGE_MODEL


def test_a_package_without_the_lines_falls_back_to_the_defaults(tmp_path):
    assert preflight._packaged_models(tmp_path) == {}
