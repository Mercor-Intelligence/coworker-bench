"""Check a task before anyone runs it: one entry, a task folder and a level in, findings out.

    from coworker_bench.check import check_task
    findings = check_task(Path("tasks/my-task"), level="static")

    cb check tasks/my-task                  # the same, from the command line

Level `manifest` (`manifest.py`) checks that the task file matches the data model; nothing else runs
on a task that does not parse. Level `static` adds `grounding`, `fairness_lint`, `chat_rules`,
`calendar_rules`, `file_rules`, `mail_rules`, a compile into a temporary folder, a trigger lint and
`decoaching`. Neither level needs Docker or a model. Errors block authoring; warnings and notes do not.
This package reads `task/` and `compiler/`; neither imports it back.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

LEVELS = ("manifest", "static")
Level = Literal["manifest", "static"]
Severity = Literal["error", "warning", "note"]


@dataclass(frozen=True)
class Finding:
    check: str  # manifest | grounding | fairness | chat | calendar | files | mail | compile | triggers | decoaching
    severity: Severity  # error blocks authoring; warning and note do not
    kind: str  # the check's own stable slug, e.g. seat-missing, beat-past-horizon
    where: str  # what it is about: a check id, an event, a file; "" when the whole task
    message: str

    def __str__(self) -> str:
        where = f" {self.where}:" if self.where else ""
        return f"[{self.severity.upper()}] {self.check}/{self.kind}{where} {self.message}"


def _severity(level: str) -> Severity:
    return "error" if level.upper() == "ERROR" else "warning"


def _manifest(manifest: Path) -> list[Finding]:
    from coworker_bench.check import manifest as check

    return [
        Finding("manifest", "error" if f.severity == "error" else "warning", f.kind, f.check_id or "", f.message)
        for f in check.lint_file(manifest)
    ]


def _static(task_dir: Path, manifest: Path) -> list[Finding]:
    from coworker_bench.check import (
        calendar_rules,
        chat_rules,
        decoaching,
        fairness_lint,
        file_rules,
        grounding,
        mail_rules,
    )
    from coworker_bench.compiler import compile_task
    from coworker_bench.compiler.assets import symlinks_in
    from coworker_bench.compiler.trigger_lint import TriggerLintError, lint_config

    findings = [
        Finding("grounding", _severity(f.level), f.kind, f.check_id, f.message) for f in grounding.lint_file(manifest)
    ]
    findings += [
        Finding("fairness", _severity(f.level), f.kind, f.where, f.message) for f in fairness_lint.lint_file(manifest)
    ]
    findings += chat_rules.lint_file(manifest)
    findings += calendar_rules.lint_file(manifest)
    findings += file_rules.lint_file(manifest)
    findings += mail_rules.lint_file(manifest)
    # Compile refuses a symlink in the seed, so each one is named here instead.
    if links := symlinks_in(task_dir):
        return findings + [
            Finding(
                "files",
                "error",
                "seed-symlink",
                link,
                "a symlink: compile refuses it, because copying it copies whatever it "
                "points to. Replace it with the file or folder itself",
            )
            for link in links
        ]
    with tempfile.TemporaryDirectory(prefix="coworker-bench-check-") as tmp:
        build_dir = Path(tmp) / "build"
        # Compile's own output is silenced; the findings report it once. A trigger lint error stops
        # compile after it wrote the coordinator config, so the lint below reports it.
        compiled = True
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(stderr := io.StringIO()):
            try:
                compile_task(task_dir, build_dir)
            except TriggerLintError:
                compiled = False
            except (Exception, SystemExit) as e:  # noqa: BLE001 — any compile failure is the finding
                return findings + [
                    Finding(
                        "compile",
                        "error",
                        "compile-failed",
                        "",
                        f"{type(e).__name__}: {e}\n{stderr.getvalue()}".rstrip(),
                    )
                ]
        config = json.loads((build_dir / "coordinator_state" / "config" / "config.json").read_text())
        findings += [
            Finding("triggers", _severity(f.level), f.kind, f.event_id, f.message) for f in lint_config(config)
        ]
        if not compiled:
            return findings
        findings += [
            Finding(
                "decoaching",
                _severity(f.level),
                f.kind,
                f.check_id,
                f"{f.token!r} in {f.surface}{f' ({f.rule})' if f.rule else ''}: …{f.snippet}…",
            )
            for f in decoaching.lint_build(task_dir, build_dir)
        ]
    return findings


def check_task(task_dir: Path, level: Level = "static") -> list[Finding]:
    """Every finding for the task in `task_dir` at `level` (see the module docstring)."""
    if level not in LEVELS:
        raise ValueError(f"level must be one of {', '.join(LEVELS)}, not {level!r}")
    task_dir = Path(task_dir).resolve()
    if (task_dir / "task.toml").is_file():
        # A Harbor package carries the task file beside its task.toml; its seed is laid out for the
        # world image, not for these checks, so every rule that reads the seed would misfire.
        return [
            Finding(
                "manifest",
                "error",
                "not-a-task-source",
                "",
                f"{task_dir.name} is a packaged task (task.toml beside the task file); check its source under tasks/",
            )
        ]
    manifest = task_dir / "task.manifest.json"
    findings = _manifest(manifest)
    if level == "manifest" or any(f.kind in ("unreadable", "shape-invalid") for f in findings):
        return findings
    return findings + _static(task_dir, manifest)


def main(argv: list[str] | None = None) -> int:
    """`cb check <task> [...] [--level L]`: print every finding; exit 1 on any error."""
    import argparse

    ap = argparse.ArgumentParser(prog="cb check", description=__doc__.splitlines()[0])
    ap.add_argument("tasks", type=Path, nargs="+", help="task folders (or their task.manifest.json)")
    ap.add_argument(
        "--level", choices=LEVELS, default="static", help="manifest: the task file only; static (default): every check"
    )
    args = ap.parse_args(argv)
    failed = 0
    for path in args.tasks:
        task_dir = path.parent if path.is_file() else path
        findings = check_task(task_dir, args.level)
        errors = sum(f.severity == "error" for f in findings)
        warnings = sum(f.severity == "warning" for f in findings)
        print(f"{task_dir.resolve().name}: {errors} error(s), {warnings} warning(s) at level {args.level}")
        for f in findings:
            print(f"  {f}")
        failed += errors > 0
    return 1 if failed else 0
