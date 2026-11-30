"""The validation tiers read the task file."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from coworker_bench.check import decoaching, fairness_lint

PROBE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "probe"


def probe(tmp_path: Path, edit=None) -> Path:
    task_dir = tmp_path / "probe-core"
    shutil.copytree(PROBE, task_dir, ignore=shutil.ignore_patterns("build"))
    manifest = json.loads((task_dir / "task.manifest.json").read_text())
    if edit:
        edit(manifest)
    (task_dir / "task.manifest.json").write_text(json.dumps(manifest))
    return task_dir


def test_decoaching_finds_a_graded_number_in_the_brief(tmp_path):
    """Decoaching must validate the manifest against a model that accepts this task file, so it scans the brief
    and finds the graded number instead of raising a validation error.
    """

    def leak(m):
        m["checks"][0]["spec"]["expect"] = [{"id": "count", "what": "the drill ran 4721 checks", "value": 4721}]
        m["assignment"]["deliverables"][0]["description"] += " It should report 4721 checks."

    findings = decoaching.lint_task_dir(probe(tmp_path, leak))
    hits = [f for f in findings if f.token == "4721" and f.level == decoaching.ERROR]
    assert hits and all(f.check_id == "checked-in-with-mira" for f in hits)


def test_decoaching_is_quiet_on_a_clean_task(tmp_path):
    assert [f for f in decoaching.lint_task_dir(probe(tmp_path)) if f.level == decoaching.ERROR] == []


def test_fairness_reads_the_gold_for_beat_reachability(tmp_path):
    """Fairness must load the gold through a model that accepts this task file, so every task with a gold gets
    its beats measured against it and none gets `gold-reach-unchecked`.
    """

    def gold(m):
        m["goldExecution"] = {
            "callSchema": 1,
            "leaves": [
                {
                    "id": "gold",
                    "kind": "gold",
                    "expected": {"overall": "PASS"},
                    "target": [{"tool": "wait", "args": {"seconds": 1800}}, {"tool": "sign_off", "args": {}}],
                }
            ],
        }

    findings = fairness_lint.lint_file(probe(tmp_path, gold) / "task.manifest.json")
    kinds = {f.kind for f in findings}
    assert "gold-reach-unchecked" not in kinds, findings
    unreached = {f.where for f in findings if f.kind == "event-unreachable-by-gold"}
    assert unreached == {"mv-ping", "mv-memo"}
