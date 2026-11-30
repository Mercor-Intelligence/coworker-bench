"""What a grade needs, from paths the caller names.

A grade reads three things: the task file (its checks, and the world it describes), the seed drive
(the shared drive before the run) and the run's final snapshot. `GradeInputs.from_paths` takes all
three; `GradeInputs.from_build` takes a compiled task's build folder, where the task file is the
`task.manifest.json` beside it. Nothing here searches for a file: a wrong path fails at that path.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TASK_FILE = "task.manifest.json"
SEED_DIR = "seed_filesystem"
SNAPSHOT_FILE = "final_snapshot.tar.gz"
# What the Harbor package calls the task file it hands the verifier.
CHECKS_FILE_NAME = "checks.json"
# The task file's parts no grade reads: the gold runs and how the task suggests it is run.
CHECKS_FILE_OMITS = ("goldExecution", "runDefaults")


def project_checks_file(manifest: dict[str, Any]) -> dict[str, Any]:
    """The task file as the verifier gets it: still a valid task with the same checks, without
    `CHECKS_FILE_OMITS` and with `goldPath` emptied (the model requires the key; grading reads no
    step of it)."""
    checks_file = {k: v for k, v in manifest.items() if k not in CHECKS_FILE_OMITS}
    if "goldPath" in checks_file:
        checks_file["goldPath"] = []
    return checks_file


@dataclass(frozen=True)
class GradeInputs:
    task_json: str
    seed_filesystem: Path
    snapshot: Path

    @property
    def manifest(self) -> dict[str, Any]:
        """The task file, parsed afresh on each read so no caller can change another's copy."""
        return json.loads(self.task_json)

    @classmethod
    def from_paths(cls, task_file: Path | str, seed_filesystem: Path | str, snapshot: Path | str) -> GradeInputs:
        task_file, seed_filesystem, snapshot = Path(task_file), Path(seed_filesystem), Path(snapshot)
        for name, path in (("task file", task_file), ("snapshot", snapshot)):
            if not path.is_file():
                raise ValueError(f"{name} is not a file: {path}")
        if not seed_filesystem.is_dir():
            raise ValueError(f"seed filesystem is not a directory: {seed_filesystem}")
        text = task_file.read_text(encoding="utf-8")
        if not isinstance(json.loads(text), dict):
            raise ValueError(f"task file is not a JSON object: {task_file}")
        return cls(task_json=text, seed_filesystem=seed_filesystem, snapshot=snapshot)

    @classmethod
    def from_build(
        cls, build_dir: Path | str, snapshot: Path | str | None = None, task_file: Path | str | None = None
    ) -> GradeInputs:
        """A compiled task: `<build>/seed_filesystem`, the snapshot (default `<build>/final_snapshot.tar.gz`)
        and the task file (default the `task.manifest.json` in the build folder's parent)."""
        build_dir = Path(build_dir)
        return cls.from_paths(
            Path(task_file) if task_file else build_dir.parent / TASK_FILE,
            build_dir / SEED_DIR,
            Path(snapshot) if snapshot else build_dir / SNAPSHOT_FILE,
        )


def read_seed(seed_filesystem: Path) -> dict[str, bytes]:
    """The seed drive: path relative to the drive root → bytes."""
    return {
        p.relative_to(seed_filesystem).as_posix(): p.read_bytes()
        for p in sorted(seed_filesystem.rglob("*"))
        if p.is_file()
    }
