"""The grounding check: every `file:` ref a check names exists in the world.

Every check names REFERENTS in its `fairBecause` and `evidence` refs. The task model already refuses
a ref that names no event, mailbox, chat space or person (`Task.resolve_ref`). What it cannot see
is the disk, so this lint grounds the one kind that lives there:

  `file:<path>`   must equal a declared assignment.deliverables[].path, or name a seeded file. Else
                  the judge is sent to a file nobody declared. Declaring a deliverable does not tell
                  the agent: the assignment, a seed or a coworker must.

Findings:
  ERROR ungrounded-file      a `file:` ref is neither a deliverable nor a seeded file
  ERROR shape-invalid        the manifest does not validate against the model (run the manifest check first)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from coworker_bench.task.loader import ManifestError, parse_manifest
from coworker_bench.task.model import Task


@dataclass
class Finding:
    level: str  # "ERROR" (grounding findings are all errors — a dangling referent is a defect)
    kind: str  # ungrounded-file | shape-invalid
    check_id: str
    message: str

    def __str__(self):
        return f"[{self.level}] {self.check_id}: {self.message}"


def lint_file(path: Path) -> list[Finding]:
    """Load a task manifest, validate its shape, then ground it. A shape error is surfaced as a
    Finding (rather than crashing a sweep) — tier 0 is the proper home for shape."""
    try:
        raw = json.loads(Path(path).read_text())
    except (OSError, json.JSONDecodeError) as e:
        return [Finding("ERROR", "shape-invalid", "-", f"could not read/parse JSON: {e}")]
    try:
        task = parse_manifest(raw)
    except ManifestError as e:
        return [
            Finding(
                "ERROR",
                "shape-invalid",
                "-",
                f"model error(s) ({e.error.error_count()}) — run the manifest check first",
            )
        ]
    seed_root = Path(path).parent / "seed_filesystem"
    seed_paths = (
        {p.relative_to(seed_root).as_posix() for p in seed_root.rglob("*") if p.is_file()}
        if seed_root.is_dir()
        else set()
    )
    return ground_task(task, seed_paths)


def ground_task(task: Task, seed_paths: set[str]) -> list[Finding]:
    """Every `file:` ref names a declared deliverable or a seeded file; the model resolves the other kinds."""
    deliverables = {d.path for d in (task.assignment.deliverables or []) if d.path}
    return [
        Finding(
            "ERROR",
            "ungrounded-file",
            c.id,
            f"ref {ref!r} names a file that is neither a declared deliverable nor a seeded file",
        )
        for c in task.checks
        for ref in [r for reason in c.fairBecause for r in reason.refs] + [e.ref for e in c.evidence]
        if ref.startswith("file:") and ref[len("file:") :] not in deliverables | seed_paths
    ]
