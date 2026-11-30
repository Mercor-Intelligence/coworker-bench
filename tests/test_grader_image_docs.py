"""What the docs say the grader image holds matches what it ships, and the grader decides triggers with the
world's own checker.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CONTENTS = REPO / "docker" / "harbor-grader.contents.txt"
DOCS = (
    "README.md",
    "docker/README.md",
    "src/coworker_bench/harbor/README.md",
    "src/coworker_bench/harbor/package.py",
    "src/coworker_bench/harbor/images.py",
    "docker/harbor-grader.Dockerfile",
    "docker/harbor-base.Dockerfile",
    "src/coworker_bench/harbor/templates/tests.Dockerfile",
    "docs/your-own-agent.md",
)


def _world_files() -> list[str]:
    prefix = "ctx/core/src/coworker_bench/environment/"
    return [line[len(prefix) :] for line in CONTENTS.read_text().splitlines() if line.startswith(prefix)]


def test_no_doc_says_the_grader_image_holds_nothing_of_the_world():
    for rel in DOCS:
        text = " ".join((REPO / rel).read_text(encoding="utf-8").split())
        for claim in ("nothing of the world", "none of the world:", "none of the world)"):
            # The agent image does hold nothing of the world; its sentences name the grader after it.
            for sentence in re.split(r"(?<=[.;])\s", text):
                head = sentence.split(claim, 1)[0]
                if claim in sentence and ("grader" in head or "judge" in head):
                    raise AssertionError(f"{rel}: {sentence}")


def test_the_docker_readme_names_every_world_file_the_grader_image_ships():
    files = _world_files()
    coordinator = [f for f in files if f.startswith("coordinator/")]
    assert len(coordinator) == 9, coordinator
    readme = (REPO / "docker" / "README.md").read_text(encoding="utf-8")
    assert "nine coordinator files" in readme
    for f in coordinator:
        name = f.removeprefix("coordinator/")
        assert name in readme or f"`{name.split('/')[0]}/`" in readme, name
    assert "environment/utils/tool_names.py" in readme
    assert any(f.startswith("apps/_shared/world_contract/") for f in files) and "`world_contract`" in readme


def test_the_root_readme_counts_the_images_it_builds():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    build = " ".join(readme.split("## Build the images", 1)[1].split("\n## ", 1)[0].split())
    builds = build.count("docker build ") + build.count("cb image build")
    assert builds == 4 and "That is four images" in build and "build all four" in build
    assert "The two images" not in readme and "build all three" not in readme


def test_the_world_trigger_checker_imports_without_loguru_or_fastmcp():
    code = (
        "import sys; sys.modules['loguru'] = None; sys.modules['fastmcp'] = None; "
        "from coworker_bench.environment.coordinator.checkpoints.check_occurrences "
        "import tool_call_matches_selector"
    )
    env = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    subprocess.run([sys.executable, "-c", code], env=env, check=True)


def test_the_grader_uses_the_world_checker_and_keeps_no_copy():
    from coworker_bench.environment.coordinator.checkpoints import check_occurrences
    from coworker_bench.grader import health

    assert health.tool_call_matches_selector is check_occurrences.tool_call_matches_selector
    source = (REPO / "src" / "coworker_bench" / "grader" / "health.py").read_text(encoding="utf-8")
    assert '"exists"' not in source and "def _condition_matches" not in source
