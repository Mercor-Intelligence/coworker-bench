"""The agent's image holds the agent loop and what it needs to reach the world, and nothing of the engine."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from coworker_bench.harbor import build, images

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def staged(tmp_path_factory) -> Path:
    return images.stage_agent_context(REPO, tmp_path_factory.mktemp("agent") / "ctx")


def shipped(staged: Path) -> set[str]:
    return set(images.context_manifest(staged))


def test_the_agent_image_ships_the_loop_and_its_lock(staged):
    files = shipped(staged)
    for path in (
        "ctx/agent/main.py",
        "ctx/agent/loop_agent/main.py",
        "ctx/agent/scripted_agent/main.py",
        "ctx/runtime/pyproject.toml",
        "ctx/runtime/uv.lock",
    ):
        assert path in files, path


def test_the_agent_image_holds_nothing_of_the_engine_the_grader_or_the_judge(staged):
    for path in sorted(shipped(staged)):
        assert path.startswith(("ctx/agent/", "ctx/runtime/")), path
        assert "judge" not in path and "grader" not in path and "gold" not in path, path
        assert "environment" not in path and "compiler" not in path, path


def test_what_ships_is_listed_in_the_contents_file(staged):
    listed = images.AGENT_CONTENTS_FILE.read_text().splitlines()
    assert listed == sorted(shipped(staged)), "run `cb image contents --target agent`"


def test_the_loop_starts_from_the_staged_tree_alone(staged):
    """The loop's own modules import with only the staged tree on the path (its third-party libraries are the
    runtime venv's, which the Dockerfile syncs).
    """
    code = (
        "import ast, sys, pathlib\n"
        "root = pathlib.Path('ctx/agent')\n"
        "bad = []\n"
        "for p in root.rglob('*.py'):\n"
        "    for n in ast.walk(ast.parse(p.read_text())):\n"
        "        mods = [n.module] if isinstance(n, ast.ImportFrom) and n.module else \\\n"
        "               [a.name for a in n.names] if isinstance(n, ast.Import) else []\n"
        "        bad += [(str(p), m) for m in mods if m.startswith('coworker_bench') and not m.startswith('coworker_bench.agent')]\n"
        "print(bad)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=staged)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]", out.stdout


def test_the_base_image_no_longer_carries_the_grader(tmp_path):
    files = set(images.context_manifest(images.stage_base_context(REPO, tmp_path / "ctx")))
    assert files == {
        "ctx/container/world_entrypoint.sh",
        "ctx/container/world_model_probe.py",
        "ctx/core/provider_env.py",
        "ctx/core/versions.py",
    }


def test_the_contents_verb_checks_the_agent_list(monkeypatch, capsys):
    monkeypatch.setattr(build, "REPO", REPO)
    assert build.main(["contents", "--target", "agent", "--check"]) == 0
    assert "harbor-agent.contents.txt is current" in capsys.readouterr().out


def test_the_agent_dockerfile_is_self_contained():
    text = (REPO / "docker" / "harbor-agent.Dockerfile").read_text()
    froms = [line for line in text.splitlines() if line.startswith("FROM ")]
    assert len(froms) == 1 and froms[0].startswith("FROM debian:"), froms
    assert "claude" not in text.lower() and "libreoffice" not in text.lower()


def test_pip_can_install_into_the_agents_python():
    """A Harbor agent other than ours installs itself with pip in this container; Debian's EXTERNALLY-MANAGED
    marker would refuse that, so the recipe removes it as the substrate's does.
    """
    text = (REPO / "docker" / "harbor-agent.Dockerfile").read_text()
    assert "rm -f /usr/lib/python3*/EXTERNALLY-MANAGED" in text
    assert "python3-pip" in text


def test_the_loop_paths_that_solve_sh_and_the_preflight_run_are_the_ones_the_image_builds():
    """The oracle's solve.sh and the preflight's agent probe run the loop inside `main`, so the image must put
    the venv and the package where they look.
    """
    from coworker_bench.harbor import preflight

    dockerfile = (REPO / "docker" / "harbor-agent.Dockerfile").read_text()
    solve = (REPO / "src" / "coworker_bench" / "harbor" / "templates" / "solve.sh").read_text()
    assert "COPY ctx/runtime/ /app/runtimes/agent/" in dockerfile
    assert "RUN cd /app/runtimes/agent && uv sync --frozen --no-dev" in dockerfile
    assert "COPY ctx/agent/ /app/src/coworker_bench/agent/" in dockerfile
    assert "PYTHONPATH=/app/src" in dockerfile
    assert "cd /app/runtimes/agent && exec uv run --frozen python -m coworker_bench.agent.main" in solve
    assert preflight.LOOP_PYTHON == "/app/runtimes/agent/.venv/bin/python"
