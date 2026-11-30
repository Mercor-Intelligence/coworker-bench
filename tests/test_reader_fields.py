"""`actors[].stance`, `goldPath[].engage` and `checks[].justification` describe the task for the people reading
it.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from coworker_bench.compiler import compile_task
from coworker_bench.grader import judge
from coworker_bench.grader.grade import load_checks
from coworker_bench.task.model import Task

REPO = Path(__file__).resolve().parents[1]
PROBE = REPO / "tests" / "fixtures" / "probe"


def world() -> dict:
    return json.loads((PROBE / "task.manifest.json").read_text())


def described(manifest: dict) -> dict:
    """The probe with every reader field set: played and never-played people, every gold step, every check."""
    for actor, stance in zip(manifest["actors"], ("supportive", "neutral", "skeptical", "adversarial"), strict=True):
        actor["stance"] = stance
    for step, engage in zip(manifest["goldPath"], ("inform", "report"), strict=False):
        step["engage"] = engage
    for check in manifest["checks"]:
        check["justification"] = "Teams rely on a colleague who checks in before going quiet."
    return manifest


def test_the_task_file_accepts_the_reader_fields():
    task = Task.model_validate(described(world()))
    assert [a.stance.value for a in task.actors] == ["supportive", "neutral", "skeptical", "adversarial"]
    assert task.goldPath[0].engage == "inform"
    assert task.checks[0].justification.startswith("Teams rely")


def test_the_reader_fields_are_optional():
    task = Task.model_validate(world())
    assert {a.stance for a in task.actors} == {None}
    assert {s.engage for s in task.goldPath} == {None}
    assert {c.justification for c in task.checks} == {None}


def test_a_stance_outside_the_vocabulary_is_refused():
    manifest = world()
    manifest["actors"][0]["stance"] = "hostile"
    with pytest.raises(ValidationError, match="stance"):
        Task.model_validate(manifest)


def test_an_unknown_field_is_still_refused():
    manifest = described(world())
    manifest["actors"][0]["mood"] = "tired"
    with pytest.raises(ValidationError, match="mood"):
        Task.model_validate(manifest)


def _build(root: Path, manifest: dict) -> dict[str, bytes]:
    task_dir = root / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build", "task.manifest.json"))
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
    build = compile_task(task_dir, root / "build", validate_gold=False)
    return {str(p.relative_to(build)): p.read_bytes() for p in build.rglob("*") if p.is_file()}


def test_the_compiled_world_does_not_change(tmp_path):
    plain = _build(tmp_path / "plain", world())
    with_fields = _build(tmp_path / "described", described(world()))
    assert plain.keys() == with_fields.keys()
    # orchestrator_config.json stamps the task file's hash, and only that differs.
    changed = sorted(k for k in plain if plain[k] != with_fields[k])
    assert changed == ["orchestrator_config.json"]
    a, b = (json.loads(d["orchestrator_config.json"]) for d in (plain, with_fields))
    assert a["revision"].pop("manifest_sha") != b["revision"].pop("manifest_sha")
    assert a == b


def test_the_judge_reads_none_of_them():
    plain, with_fields = world(), described(world())
    assert [judge.render_claim(c) for c in load_checks(plain)] == [
        judge.render_claim(c) for c in load_checks(with_fields)
    ]
    assert "Teams rely" not in "".join(judge.render_claim(c) for c in load_checks(with_fields))
