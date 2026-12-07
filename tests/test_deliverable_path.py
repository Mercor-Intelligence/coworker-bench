"""A deliverable needs a path only when it is a file."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from coworker_bench.check import check_task
from coworker_bench.check.grounding import ground_task
from coworker_bench.compiler.deliverables import render_deliverables
from coworker_bench.task.model import Task

PROBE = Path(__file__).resolve().parent / "fixtures" / "probe"
REPLY = {"id": "reply", "description": "A reply to the requester that confirms the drill ran."}


def probe_manifest() -> dict:
    manifest = json.loads((PROBE / "task.manifest.json").read_text())
    manifest["assignment"]["deliverables"].append(dict(REPLY))
    return manifest


def test_a_deliverable_needs_a_path_only_when_it_is_a_file():
    task = Task.model_validate(probe_manifest())
    status, reply = task.assignment.deliverables
    assert status.path == "drill/status.md"
    assert reply.path is None
    section = render_deliverables(task)
    assert f"- **`drill/status.md`** — {status.description}" in section
    assert f"- {REPLY['description']}" in section
    assert "`None`" not in section


def test_a_file_ref_grounds_only_on_a_deliverable_that_has_a_path():
    task = Task.model_validate(probe_manifest())
    task.checks[0].evidence[0].ref = "file:drill/status.md"
    assert ground_task(task, set()) == []
    task.checks[0].evidence[0].ref = "file:reply"
    assert [f.kind for f in ground_task(task, set())] == ["ungrounded-file"]


def test_a_task_with_a_pathless_deliverable_checks_as_cleanly_as_one_without(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    def findings(name: str, manifest: dict) -> set[tuple[str, str, str]]:
        task_dir = tmp_path / name
        shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build"))
        (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
        return {(f.check, f.severity, f.kind) for f in check_task(task_dir, "static")}

    base = json.loads((PROBE / "task.manifest.json").read_text())
    assert findings("pathless", probe_manifest()) == findings("base", base)
