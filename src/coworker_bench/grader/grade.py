"""Grade one recorded run: `grade(inputs) -> GradeResult`, and the command line.

    cb grade <task>/build [--snapshot S] [--task FILE] [--per-check] [--votes N] [--json]

The pipeline, one module per step:

    inputs.py   the task file, the seed drive and the snapshot, from named paths
    run.py      the recorded run, read once
    health.py   the events the agent cut off by signing off (for the judge), then whether the world worked
    judge.py    the world summary, and the AI judge's verdict on each check
    score.py    quotes checked, each check's outcome, the grade and its score, run health applied

Exit codes of the command line: 0 PASS, 1 FAIL, 2 the task file is not a valid task, 3 no judge can
run here, 4 no grade (VOID or INCOMPLETE).
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from coworker_bench.grader import health, judge, score
from coworker_bench.grader.claude_code import AgentUnavailable
from coworker_bench.grader.inputs import GradeInputs, read_seed
from coworker_bench.grader.model_routes import coworker_routes, model_route
from coworker_bench.grader.run import Run
from coworker_bench.grader.score import GradeResult
from coworker_bench.task.loader import ManifestError, parse_manifest
from coworker_bench.task.model import Check, Rubric


class NotATask(RuntimeError):
    """The task file is not a valid task, so it has no checks to grade."""


def load_checks(manifest: dict) -> list[Check]:
    """A task file → the checks it is graded on, or `NotATask` saying why it cannot be graded."""
    try:
        checks = parse_manifest(manifest).checks
    except ManifestError as e:
        raise NotATask(f"task {manifest.get('id', '?')!r}: not a valid manifest — {e}") from e
    return Rubric(checks=checks).checks  # refuses duplicate check ids


def grade(
    inputs: GradeInputs,
    *,
    checks: list[Check] | None = None,
    batch: bool = True,
    votes: int = 1,
    work_root: Path | None = None,
    runner: judge.Runner | None = None,
    model: str | None = None,
    call_args: dict[str, Any] | None = None,
) -> GradeResult:
    """Grade one run.

    `checks` defaults to the task file's own. `batch=False` gives each check its own judge session;
    `votes` runs each session that many times. `work_root` keeps everything the judge read. `runner`
    stands in for Claude Code (tests); `model` and `call_args` choose the judge model and its options."""
    manifest = inputs.manifest
    if checks is None:
        checks = load_checks(manifest)
    run = Run.open(inputs.snapshot)
    seed = read_seed(inputs.seed_filesystem)
    world = judge.world_summary(manifest, run, health.agent_ended(checks, run, manifest))

    spend: dict[str, Any] = {}
    began = time.monotonic()
    judged = judge.ask(
        checks,
        world,
        run,
        seed,
        batch=batch,
        votes=votes,
        work_root=work_root,
        runner=runner,
        spend=spend,
        model=model,
        call_args=call_args,
    )
    result = score.score(checks, judged, run, seed, world)
    coworkers = (
        health.coworker_judge(run, model=model, call_args=call_args, work_root=work_root and work_root / "coworkers")
        if health.coworkers_enabled()
        else None
    )
    result = score.with_run_health(result, health.check(manifest, run, coworkers))
    judge_model = next((j.model for j in judged.values()), None)
    options = call_args or {}
    return result.model_copy(
        update={
            "judgeCostUsd": spend.get("usd"),
            "judgeDurationS": round(time.monotonic() - began, 1),
            "judgeTurns": spend.get("turns"),
            "judgeUsage": spend.get("usage") or None,
            "judgeSessions": spend.get("sessions") or None,
            "judgeModel": judge_model,
            "judgeRoute": model_route(judge_model, options.get("reasoning_effort", options.get("effort")))
            if judge_model
            else None,
            "coworkerRoutes": coworker_routes(run),
        }
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Grade a run's final snapshot against its task.")
    ap.add_argument("build_dir", type=Path, help="the task's compiled build folder")
    ap.add_argument("--snapshot", type=Path, help="default <build_dir>/final_snapshot.tar.gz")
    ap.add_argument("--task", type=Path, help="the task file (default <build_dir>/../task.manifest.json)")
    ap.add_argument("--per-check", action="store_true", help="one judge session per check")
    ap.add_argument("--votes", type=int, default=1)
    ap.add_argument(
        "--work-root", type=Path, help="keep the world summary, snapshot, seed drive and judge reports here"
    )
    ap.add_argument("--json", action="store_true", help="print the full result")
    args = ap.parse_args(argv)
    try:
        inputs = GradeInputs.from_build(args.build_dir, args.snapshot, args.task)
        res = grade(inputs, batch=not args.per_check, votes=args.votes, work_root=args.work_root)
    except (ValueError, NotATask) as e:
        print(f"cannot grade: {e}", file=sys.stderr)
        return 2
    except AgentUnavailable as e:
        # No judge is not a FAIL: a caller that counted it as one would record a zero for an ungraded run.
        print(f"cannot grade: {e}", file=sys.stderr)
        return 3
    print_result(res)
    if args.json:
        print(res.model_dump_json(indent=2))
    return 0 if res.overall == "PASS" else 1 if res.overall == "FAIL" else 4


def print_result(res: GradeResult) -> None:
    print(
        f"OVERALL: {res.overall}"
        + (f"  score {res.final_score:.3f}" if res.final_score is not None else "  (no score)")
        + f"  [{len(res.counted)} counted"
        + (f", {len(res.ungradeable)} ungradeable" if res.ungradeable else "")
        + "]"
    )
    for r in res.checks:
        mark = {"pass": "ok", "fail": "FAIL"}.get(r.outcome, r.outcome)
        print(
            f"  [{mark:>11}] {r.id}"
            + (f"  ({r.ungradeable})" if r.ungradeable else "")
            + (f"  ⚠ {r.warning}" if r.warning else "")
            + (f"  ⚠ {r.unverified_quotes} unverified quote(s)" if r.unverified_quotes else "")
        )
    if res.quotes_checked:
        print(f"  quotes: {res.quotes_checked} checked, {res.quotes_unverified} unverified")
    health_record = res.runHealth or {}
    for reason in health_record.get("reasons") or []:
        print(f"  run health: {reason}")
    # What could not be read: the reason an INCOMPLETE grade has no score.
    for unknown in health_record.get("unknown") or []:
        print(f"  run health unknown: {unknown}")
    if rules := health_record.get("coworkers_unknown"):
        print(f"  coworker rules unknown (the grade stands): {rules}")


if __name__ == "__main__":
    raise SystemExit(main())
