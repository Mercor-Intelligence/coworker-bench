"""Which revision of a task a build was compiled from.

`compile_task` stamps `task_revision(task_dir)` into `build/orchestrator_config.json`, so a grade
record can say which version of the task it scored. Two hashes decide it:

- `manifest_sha`: sha256 over the task file with `_`-annotation keys stripped and keys sorted, so
  reformatting the file or editing a design note does not count as a change;
- `world_sha`: sha256 over the seeded world (files, chat history, app data), which the task file
  alone cannot see.

The git commit and dirty flag are provenance for a person reading the record, never used to compare.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parents[3]


class TaskRevision(BaseModel):
    """Which revision of the task a record was produced against. `manifest_sha` and `world_sha` decide freshness;
    the rest is provenance."""

    manifest_sha: str | None = None
    world_sha: str | None = None
    git_commit: str | None = None
    git_dirty: bool | None = None
    image_id: str | None = None  # only meaningful for the docker checks


def canonical_manifest(task_dir: Path) -> str | None:
    """The task file with `_`-annotations stripped, keys sorted and separators stable, so reformatting or an
    annotation-only edit is not a revision change."""
    m = Path(task_dir) / "task.manifest.json"
    if not m.is_file():
        return None
    try:
        raw = json.loads(m.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    from coworker_bench.task.loader import strip_annotations

    return json.dumps(strip_annotations(raw), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def manifest_sha(task_dir: Path) -> str | None:
    """sha256 of `canonical_manifest`; None when the folder has no task.manifest.json."""
    canon = canonical_manifest(task_dir)
    return hashlib.sha256(canon.encode()).hexdigest() if canon is not None else None


# The seeded world the checks certify: inputs the agent can read on turn one, never run output.
_WORLD_DIRS = ("seed_filesystem", "seed_appsdata")
# Outputs, caches and compiled copies; hashing `build/` would make the key move on every compile.
_WORLD_EXCLUDE = ("build", "__pycache__", ".git")


def world_sha(task_dir: Path) -> str | None:
    """sha256 over the seeded world, the files the agent can open, which `manifest_sha` cannot see. Relative paths
    are sorted, each contributing its path and bytes, so a rename moves the key. None when the task has no seed
    surfaces."""
    task_dir = Path(task_dir)
    h = hashlib.sha256()
    seen = 0
    paths: list[tuple[str, Path]] = []
    for name in _WORLD_DIRS:
        root = task_dir / name
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            rel = p.relative_to(task_dir)
            if any(part in _WORLD_EXCLUDE for part in rel.parts):
                continue
            paths.append((str(rel), p))
    for rel, p in sorted(paths):
        try:
            data = p.read_bytes()
        except OSError:
            continue  # unreadable file: skip rather than crash a key computation
        h.update(rel.encode())
        h.update(b"\0")
        h.update(hashlib.sha256(data).digest())
        seen += 1
    return h.hexdigest() if seen else None


def _git(*args: str) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def task_revision(task_dir: Path) -> TaskRevision:
    """The revision key for `task_dir` right now. Git provenance is best-effort and informational."""
    task_dir = Path(task_dir)
    dirty = None
    commit = _git("rev-parse", "--short", "HEAD")
    if commit is not None:
        status = _git("status", "--porcelain", "--", str(task_dir))
        dirty = bool((status or "").strip())
    return TaskRevision(
        manifest_sha=manifest_sha(task_dir),
        world_sha=world_sha(task_dir),
        git_commit=commit,
        git_dirty=dirty,
        image_id=os.environ.get("CB_IMAGE") or os.environ.get("IMAGE_TAG"),
    )
