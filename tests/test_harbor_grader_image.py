"""The verifier's image holds the grader and the judge, and of the world only what the grader imports."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from coworker_bench.harbor import build, images

REPO = Path(__file__).resolve().parents[1]
CORE = Path("ctx") / "core"


@pytest.fixture(scope="module")
def staged(tmp_path_factory) -> Path:
    return images.stage_grader_context(REPO, tmp_path_factory.mktemp("grader") / "ctx")


def shipped(staged: Path) -> set[str]:
    return set(images.context_manifest(staged))


def test_the_grader_image_ships_the_grader_the_judge_and_their_inputs(staged):
    files = shipped(staged)
    for path in (
        "ctx/core/src/coworker_bench/grader/judge.py",
        "ctx/core/src/coworker_bench/grader/judge_instructions.md",
        "ctx/core/src/coworker_bench/task/loader.py",
        "ctx/core/src/coworker_bench/provider_env.py",
        "ctx/core/pyproject.toml",
        "ctx/core/uv.lock",
        "ctx/container/grade_to_reward.py",
        "ctx/judge-tools/requirements.txt",
    ):
        assert path in files, path


def test_the_grader_image_holds_no_world_agent_or_gold_code(staged):
    src = "ctx/core/src/coworker_bench/"
    for path in sorted(shipped(staged)):
        assert not path.startswith(src + "agent/"), path
        assert not path.startswith(src + "harbor/agent.py"), path
        assert not path.startswith(src + "environment/apps/") or "/_shared/world_contract/" in path, path
        assert "/environment/gateway" not in path and "server.py" not in path, path
        assert not Path(path).name.startswith(("gold_", "vca_prompts")), path
        assert Path(path).name not in {"world_entrypoint.sh", "world.Dockerfile"}, path
    top = {p[len(src) :].split("/")[0] for p in shipped(staged) if p.startswith(src)}
    assert top <= {"compiler", "environment", "grader", "task", "provider_env.py", "versions.py"}, top


def test_what_ships_is_listed_in_the_contents_file(staged):
    listed = images.GRADER_CONTENTS_FILE.read_text().splitlines()
    assert listed == sorted(shipped(staged)), "run `cb image contents --target grader`"


def test_the_grader_runs_from_the_staged_tree_alone(staged):
    pytest.importorskip("pydantic")
    env = {"PYTHONPATH": str(staged / CORE / "src"), "PATH": "/usr/bin:/bin"}
    code = (
        "import runpy, sys\n"
        "sys.argv = ['grade_to_reward.py', '--help']\n"
        f"runpy.run_path({str(staged / 'ctx' / 'container' / 'grade_to_reward.py')!r}, run_name='__main__')\n"
    )
    out = subprocess.run([sys.executable, "-s", "-c", code], env=env, capture_output=True, text=True, cwd=staged)
    assert out.returncode == 0, out.stderr
    assert "--snapshot" in out.stdout


def test_every_module_the_grader_loads_is_shipped(staged):
    pytest.importorskip("pydantic")
    code = (
        "import importlib, os, sys\n"
        "for m in ('claude_code', 'grade', 'inputs', 'score', 'judge', 'health', 'run', 'posthoc'):\n"
        "    importlib.import_module('coworker_bench.grader.' + m)\n"
        "print('\\n'.join(sorted(os.path.realpath(sys.modules[n].__file__) for n in sys.modules\n"
        "      if n.startswith('coworker_bench') and getattr(sys.modules[n], '__file__', None))))\n"
    )
    out = subprocess.run(
        [sys.executable, "-s", "-c", code],
        capture_output=True,
        text=True,
        cwd=staged,
        env={"PYTHONPATH": str(REPO / "src"), "PATH": "/usr/bin:/bin"},
    )
    assert out.returncode == 0, out.stderr
    for path in out.stdout.split():
        rel = Path(path).relative_to((REPO / "src").resolve()).as_posix()
        assert f"ctx/core/src/{rel}" in shipped(staged), rel


def test_the_contents_verb_checks_the_grader_list(monkeypatch, capsys):
    monkeypatch.setattr(build, "REPO", REPO)
    assert build.main(["contents", "--target", "grader", "--check"]) == 0
    assert "harbor-grader.contents.txt is current" in capsys.readouterr().out


def test_the_grader_dockerfile_is_self_contained():
    text = (REPO / "docker" / "harbor-grader.Dockerfile").read_text()
    froms = [line for line in text.splitlines() if line.startswith("FROM ")]
    assert len(froms) == 1 and froms[0].startswith("FROM debian:"), froms
    assert "COPY --chmod=0700 ctx/core/ /app/" in text


def test_the_grader_installs_dependencies_without_building_the_project(staged):
    assert not (staged / CORE / "README.md").exists()
    sync = next(line for line in (staged / "Dockerfile").read_text().splitlines() if "uv sync" in line)
    assert "--no-install-project" in sync.split()


def test_the_verifier_does_not_put_the_grader_venv_on_the_judges_path():
    """`uv run` prepends /app/.venv/bin to PATH; the judge inherits it and its `python3` would lack the
    document libraries the image installs into the system Python.
    """
    script = (Path(__file__).resolve().parents[1] / "src/coworker_bench/harbor/templates/test.sh").read_text()
    grade_line = next(
        line for line in script.splitlines() if "grade_to_reward.py" in line and not line.lstrip().startswith("#")
    )
    assert "uv run" not in grade_line
    assert grade_line.startswith('cd / && "$GRADER_PYTHON" ')
    assert "GRADER_PYTHON=/app/.venv/bin/python" in script.splitlines()
