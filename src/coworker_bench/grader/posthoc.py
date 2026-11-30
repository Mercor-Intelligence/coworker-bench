"""Coworker run health judged on a finished run, kept apart from its grade.

    cb health <task>/build [--snapshot S] [--task FILE] [--out FILE] [--model M] [--json]

Input: the task file and a run's final snapshot (a compiled build folder holds both). Output: a record,
`run-health-posthoc.json` beside the snapshot unless `--out` says otherwise, holding the run's `RunHealth`
with the coworker-rules judge on. The grade is neither read nor written: `grade.json` is never touched.

A judge pass that fails is run once more; when both fail the record keeps both reasons and its status
is `failed`. The judge model is the grade judge's: `--model`, else `JUDGE_MODEL` in `versions.py`, and
`CB_JUDGE_MODEL` overrides either.

Exit codes: 0 record written with a verdict, 2 the inputs are unusable, 3 no judge can run here,
4 the record is written but the judge never gave a verdict (status `failed`: the judge failed twice, or the
check stopped before reaching it, and the reason is kept in `unknown`).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from coworker_bench.grader import claude_code, health
from coworker_bench.grader.claude_code import AgentUnavailable
from coworker_bench.grader.health import CoworkerGrid, JudgementRefused, RunHealth
from coworker_bench.grader.run import Run
from coworker_bench.task.model import Task

RECORD = "run-health-posthoc.json"
SNAPSHOT_FILE = "final_snapshot.tar.gz"
TASK_FILE = "task.manifest.json"

Judge = Callable[[str], tuple[dict[str, Any], float | None]]


def with_one_retry(grid: Callable[[], CoworkerGrid]) -> CoworkerGrid:
    """Run the judged grid; when it fails, run it once more. A second failure names both reasons."""
    try:
        return grid()
    except AgentUnavailable:
        raise
    except Exception as first:  # noqa: BLE001 - a refused, timed-out or crashed pass is judged once more
        try:
            return grid()
        except AgentUnavailable:
            raise
        except Exception as second:  # noqa: BLE001
            raise JudgementRefused(
                f"{type(first).__name__}: {first}; retry: {type(second).__name__}: {second}",
                getattr(second, "cost_usd", None),
            ) from second


def assess(manifest: dict, run: Run, *, model: str | None = None, judge: Judge | None = None) -> dict[str, Any]:
    """The run's health record. `judge` stands in for Claude Code (tests).

    Raises `AgentUnavailable` when no judge can run here: the health check turns any error from the judge
    into an unknown, so the failure is kept aside and raised once the check returns."""
    chosen = claude_code.judge_model(model)
    if judge is None:
        claude_code.ensure_available()
    unavailable: list[AgentUnavailable] = []
    verdicts: list[CoworkerGrid] = []

    def coworkers(task: Task) -> CoworkerGrid:
        ask = judge or health.claude_rules_judge(run, model=chosen)
        try:
            grid = with_one_retry(lambda: health.rule_grid(task, run, ask))
            verdicts.append(grid)
            return grid
        except AgentUnavailable as e:
            unavailable.append(e)
            raise

    result: RunHealth = health.check(manifest, run, coworkers)
    if unavailable:
        raise unavailable[0]
    # A check that stopped before the judge (an invalid task, an unreadable record) leaves no verdict.
    judged = bool(verdicts) and result.coworkers is not None
    return {"status": "completed" if judged else "failed", "model": chosen, "runHealth": result.model_dump(mode="json")}


def write_record(record: dict[str, Any], out: Path) -> Path:
    """Write `record` to `out`; refuses a grade file, so a health record can never replace a grade."""
    if out.name.startswith("grade"):
        raise ValueError(f"refusing to write a health record over a grade file: {out}")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out


def _inputs(build_dir: Path, snapshot: Path | None, task_file: Path | None) -> tuple[dict, Path]:
    snapshot = snapshot or build_dir / SNAPSHOT_FILE
    task_file = task_file or build_dir.parent / TASK_FILE
    for name, path in (("snapshot", snapshot), ("task file", task_file)):
        if not path.is_file():
            raise ValueError(f"{name} is not a file: {path}")
    manifest = json.loads(task_file.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError(f"task file is not a JSON object: {task_file}")
    return manifest, snapshot


def main(argv: list[str] | None = None, *, judge: Judge | None = None) -> int:
    ap = argparse.ArgumentParser(description="Judge coworker run health on a finished run, apart from its grade.")
    ap.add_argument("build_dir", type=Path, help="the task's compiled build folder")
    ap.add_argument("--snapshot", type=Path, help="default <build_dir>/final_snapshot.tar.gz")
    ap.add_argument("--task", type=Path, help="the task file (default <build_dir>/../task.manifest.json)")
    ap.add_argument("--out", type=Path, help=f"the record to write (default {RECORD} beside the snapshot)")
    ap.add_argument("--model", help="the judge model (default the grade judge's)")
    ap.add_argument("--json", action="store_true", help="print the record")
    args = ap.parse_args(argv)
    try:
        manifest, snapshot = _inputs(args.build_dir, args.snapshot, args.task)
        record = assess(manifest, Run.open(snapshot), model=args.model, judge=judge)
        out = write_record(record, args.out or snapshot.parent / RECORD)
    except AgentUnavailable as e:
        print(f"cannot judge: {e}", file=sys.stderr)
        return 3
    except (ValueError, OSError) as e:
        print(f"cannot judge: {e}", file=sys.stderr)
        return 2
    run_health = record["runHealth"]
    print(f"run health: {run_health['verdict']}  ({record['status']}, judge {record['model']})  -> {out}")
    for line in run_health["reasons"] + run_health["unknown"]:
        print(f"  {line}")
    if run_health.get("coworkers_unknown"):
        print(f"  coworker rules unknown: {run_health['coworkers_unknown']}")
    if args.json:
        print(json.dumps(record, indent=2, sort_keys=True))
    return 0 if record["status"] == "completed" else 4


if __name__ == "__main__":
    raise SystemExit(main())
