"""The cb command line: compile, check, package, run and grade tasks on your own machine.

    PYTHONPATH=src uv run python -m coworker_bench.cli <command> --help

Each command is a thin wrapper over a function the rest of the package already has, so the command
line and the code never disagree about what a step does.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path

from coworker_bench.provider_env import model_provider_overrides
from coworker_bench.versions import AGENT_MODEL, HARBOR_VERSION, PACKAGE_FORMAT_VERSION

# The agents `run --agent` names. Our reference agent is one named choice and the default; any other
# value goes to Harbor's `-a` as given, so a Harbor agent name (`claude-code`) or an import path
# (`my_agent:MyAgent`, with its folder on PYTHONPATH) works too. `run` installs this checkout's
# `agent` extra into Harbor's process and stages a shim for jobs that resume later.
LOOP_AGENT = "loop"
REFERENCE_AGENT_MODULE = "coworker_bench_reference_agent"
INSTALLED_AGENT = f"{REFERENCE_AGENT_MODULE}:ReferenceAgent"
NAMED_AGENTS = {LOOP_AGENT: INSTALLED_AGENT}
STAGED_AGENT_DIR = "coworker-bench-agent"


def stage_reference_agent(jobs_dir: Path) -> None:
    """Write an import shim that stays available to Harbor jobs resumed from this checkout."""
    folder = jobs_dir / STAGED_AGENT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{REFERENCE_AGENT_MODULE}.py").write_text(
        "from coworker_bench.harbor.agent import ReferenceAgent\n", encoding="utf-8"
    )


def cmd_compile(args: argparse.Namespace) -> int:
    from coworker_bench.compiler import _main

    argv = [str(args.task_dir)] + (["--build-dir", str(args.build_dir)] if args.build_dir else [])
    return _main(argv)


def cmd_check(args: argparse.Namespace) -> int:
    from coworker_bench.check import main

    return main([str(p) for p in args.tasks] + ["--level", args.level])


def cmd_package(args: argparse.Namespace) -> int:
    from coworker_bench.harbor.package import main

    argv = [str(p) for p in args.task_dirs] + ["--out", str(args.out)]
    if args.base_image:
        argv += ["--base-image", args.base_image]
    if args.agent_image:
        argv += ["--agent-image", args.agent_image]
    if args.grader_image:
        argv += ["--grader-image", args.grader_image]
    if args.compile:
        argv.append("--compile")
    if args.timeout is not None:
        argv += ["--timeout", str(args.timeout)]
    if args.snapshot:
        argv += ["--snapshot", args.snapshot]
    return main(argv)


def harbor_run_argv(
    package: Path, *, model: str | None, oracle: bool, jobs_dir: Path, attempts: int, agent: str = LOOP_AGENT
) -> list[str]:
    project = Path(__file__).resolve().parents[3]
    argv = [
        "uvx",
        "--with",
        f"{project}[agent]",
        f"harbor@{HARBOR_VERSION}",
        "run",
        "-p",
        str(package),
        "-e",
        "docker",
        "-o",
        str(jobs_dir),
        "-y",
    ]
    if attempts > 1:
        argv += ["-k", str(attempts)]
    if oracle:
        return argv[:5] + ["-a", "oracle"] + argv[5:]
    return argv[:5] + ["-a", NAMED_AGENTS.get(agent, agent)] + (["-m", model] if model else []) + argv[5:]


def cmd_run(args: argparse.Namespace) -> int:
    if args.attempts < 1:
        print(f"-k/--attempts must be 1 or more, got {args.attempts}", file=sys.stderr)
        return 2
    package = args.package.resolve()
    if not (package / "task.toml").is_file():
        print(f"not a packaged task (no task.toml): {package}", file=sys.stderr)
        return 2
    if (error := package_format_error(package)) is not None:
        print(error, file=sys.stderr)
        return 2
    # Harbor's oracle plays the gold answer, which fits only the gold world, so `--agent oracle` is the
    # same run as `--oracle`.
    oracle = args.oracle or args.agent == "oracle"
    # Without solution/ Harbor's oracle has nothing to play, and the world would fail only after the
    # images build and it boots. Say so here instead.
    if oracle and not (package / "solution").is_dir():
        print("this task has no gold answer; --oracle needs one", file=sys.stderr)
        return 2
    # The gold world's coworkers are scripted for the gold answer: only the oracle may play in it. Harbor
    # would pass a CB_WORLD_GOLD left set in this shell on to the world.
    if not oracle and os.environ.get("CB_WORLD_GOLD", "").strip().lower() in ("1", "true", "yes"):
        print(
            f"CB_WORLD_GOLD is set, which boots the gold world for --oracle only; unset it to run {args.agent}",
            file=sys.stderr,
        )
        return 2
    argv = harbor_run_argv(
        package,
        model=args.model,
        oracle=oracle,
        jobs_dir=args.jobs_dir.expanduser(),
        attempts=args.attempts,
        agent=args.agent,
    )
    job_dir = args.jobs_dir.expanduser() / f"cb-{uuid.uuid4().hex}"
    argv += ["--job-name", job_dir.name]
    env_note = "CB_WORLD_GOLD=1 " if oracle else ""
    try:
        model_overrides, route = model_provider_overrides(os.environ)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if route:
        print(route, file=sys.stderr)
    env_note += "".join(f"{name}={shlex.quote(model)} " for name, model in model_overrides.items())
    staged = args.jobs_dir.expanduser() / STAGED_AGENT_DIR
    python_path = os.pathsep.join(filter(None, [str(staged), os.environ.get("PYTHONPATH", "")]))
    command = f"$ {env_note}PYTHONPATH={shlex.quote(python_path)} {shlex.join(argv)}"
    if args.dry_run:
        print(command)
        return 0
    # The loop-only probe of the agent's model runs the model through our loop; another agent calls its
    # model its own way, so only the coworkers and the judge are probed for it.
    if not args.no_preflight and not _preflight_ok(
        None if oracle else args.model or _package_model(package),
        _from_image(package, "world.Dockerfile", "coworker-bench-base:local"),
        agent_image=_from_image(package, "Dockerfile", "coworker-bench-agent:local"),
        probe_agent=args.agent == LOOP_AGENT,
        package=package,
        model_overrides=model_overrides,
    ):
        print("fix the key or model above, or pass --no-preflight", file=sys.stderr)
        print("preflight failed; Harbor was not started", file=sys.stderr)
        return 2
    stage_reference_agent(args.jobs_dir.expanduser())
    # Printed only once Harbor is about to start, so the line never reads as a run that began.
    print(command, flush=True)
    env = {**os.environ, **model_overrides, "PYTHONPATH": python_path}
    if oracle:
        env["CB_WORLD_GOLD"] = "1"
    rc = subprocess.run(argv, env=env).returncode
    return rc or _check_job_rewards(job_dir, args.attempts)


def _check_job_rewards(job_dir: Path, attempts: int) -> int:
    trials = sorted(path for path in job_dir.glob("*") if (path / "result.json").is_file())
    if len(trials) != attempts:
        print(f"expected {attempts} trial(s), found {len(trials)} under {job_dir}", file=sys.stderr)
        return 1
    failed = False
    for trial in trials:
        result = _json_object(trial / "result.json")
        verifier = trial / "verifier"
        reward = _json_object(verifier / "reward.json")
        if result is None:
            problem = "no readable trial result.json"
        elif result.get("exception_info") is not None:
            problem = (
                f"Harbor recorded a trial exception; {_ungraded_reason(verifier)}"
                if reward is None
                else ("Harbor recorded a trial exception")
            )
        elif reward is None:
            problem = _ungraded_reason(verifier)
        elif type(reward.get("reward")) not in (int, float):
            problem = "reward.json has no numeric reward"
        else:
            continue
        print(f"{trial}: {problem}", file=sys.stderr)
        failed = True
    return int(failed)


def cmd_grade(args: argparse.Namespace) -> int:
    from coworker_bench.grader.grade import main

    argv = [str(args.build_dir)]
    if args.task:
        argv += ["--task", str(args.task)]
    if args.snapshot:
        argv += ["--snapshot", str(args.snapshot)]
    if args.json:
        argv.append("--json")
    return main(argv)


def cmd_health(args: argparse.Namespace) -> int:
    from coworker_bench.grader.posthoc import main

    argv = [str(args.build_dir)]
    for flag, value in (
        ("--task", args.task),
        ("--snapshot", args.snapshot),
        ("--out", args.out),
        ("--model", args.model),
    ):
        if value:
            argv += [flag, str(value)]
    if args.json:
        argv.append("--json")
    return main(argv)


def cmd_gold(args: argparse.Namespace) -> int:
    from coworker_bench.check.gold import TRUST_FLAG, main

    argv = [str(args.task_dir)] + (["--no-judge"] if args.no_judge else [])
    for leaf in args.leaf or []:
        argv += ["--leaf", leaf]
    if args.work_root:
        argv += ["--work-root", str(args.work_root)]
    if args.trusted:
        argv.append(TRUST_FLAG)
    return main(argv)


def cmd_preflight(args: argparse.Namespace) -> int:
    try:
        model_overrides, route = model_provider_overrides(os.environ)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if route:
        print(route, file=sys.stderr)
    return (
        0
        if _preflight_ok(
            None if args.oracle else args.model,
            args.base_image,
            agent_image=args.agent_image,
            probe_agent=args.agent == LOOP_AGENT,
            model_overrides=model_overrides,
        )
        else 2
    )


def package_format_error(package: Path) -> str | None:
    """Why this package cannot be run by this version of the tool, or None when it can.

    The packager stamps `coworker_bench_package_format` into task.toml. A package with none, an older
    value or a newer one was written for a different layout than this version runs."""
    try:
        metadata = tomllib.loads((package / "task.toml").read_text(encoding="utf-8")).get("metadata", {})
    except (OSError, tomllib.TOMLDecodeError) as e:
        return f"cannot read {package / 'task.toml'}: {e}"
    found = metadata.get("coworker_bench_package_format")
    if found == PACKAGE_FORMAT_VERSION and not isinstance(found, bool):
        return None
    if not isinstance(found, int) or isinstance(found, bool) or found < PACKAGE_FORMAT_VERSION:
        was = "has no package format version" if found is None else f"is package format {found!r}"
        return (
            f"this package {was}; this version of cb runs format {PACKAGE_FORMAT_VERSION}. "
            f"Re-package the task with `cb package`."
        )
    return (
        f"this package is format {found}, newer than the format {PACKAGE_FORMAT_VERSION} this "
        f"version of cb runs. Upgrade Coworker Bench, or re-package the task with this version "
        f"(`cb package`)."
    )


def _package_model(package: Path) -> str:
    """The model a package runs the agent on when `--model` is not given: the task's own, written
    into task.toml by the packager."""
    try:
        env = tomllib.loads((package / "task.toml").read_text(encoding="utf-8"))["environment"]["env"]
        return env["CB_AGENT_MODEL"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return AGENT_MODEL


def _from_image(package: Path, dockerfile: str, default: str) -> str:
    """The image a package's container builds on: the first FROM of `environment/<dockerfile>`
    (`Dockerfile` is the agent's container, `world.Dockerfile` the world's), else `default`."""
    path = package / "environment" / dockerfile
    if path.is_file():
        for line in path.read_text().splitlines():
            if line.strip().upper().startswith("FROM "):
                return line.split(None, 1)[1].strip()
    return default


def _preflight_ok(
    agent_model: str | None,
    image: str,
    *,
    agent_image: str,
    probe_agent: bool = True,
    package: Path | None = None,
    model_overrides: dict[str, str] | None = None,
) -> bool:
    """Print one line per model check; True when every check passed. `image` is the world's image,
    where the coworkers are probed; the agent is probed in `agent_image`."""
    from coworker_bench.harbor.preflight import check_models

    ok = True
    for check in check_models(
        agent_model,
        image,
        agent_image=agent_image,
        probe_agent=probe_agent,
        package=package,
        model_overrides=model_overrides,
    ):
        status = "ok" if check.error is None else f"FAIL  {check.error}"
        print(f"{check.role:11}{check.model:58} {status}  {check.seconds:.1f}s")
        ok = ok and check.error is None
    return ok


def cmd_desktop(args: argparse.Namespace) -> int:
    from coworker_bench.desktop.main import run

    return run(args)


def cmd_results(args: argparse.Namespace) -> int:
    if not args.job_dir.exists():
        print(f"{args.job_dir} does not exist yet; run cb run first", file=sys.stderr)
        return 1
    trials = _trials(args.job_dir)
    if not trials:
        print(f"no trials under {args.job_dir}", file=sys.stderr)
        return 1
    print(f"{'trial':48} {'verdict':11} reward")
    for t in trials:
        verifier = t / "verifier"
        if not (verifier / "reward.json").is_file():
            print(f"{t.name:48} {'ungraded':11} -      {_ungraded_reason(verifier)}")
            continue
        reward, grade = _json_object(verifier / "reward.json"), verifier / "grade.json"
        if reward is None or not isinstance(reward.get("reward", 0.0), (int, float)):
            print(f"{t.name:48} {'unreadable':11} -      reward.json is not a reward")
            continue
        overall = (_json_object(grade) or {}).get("overall", "?") if grade.is_file() else "?"
        print(f"{t.name:48} {overall!s:11} {reward.get('reward', 0.0):.3f}")
    return 0


def _trials(job_dir: Path) -> list[Path]:
    """The trial folders under a Harbor job, or under a folder of jobs: `<job>/<trial>/verifier`.

    Harbor makes each trial's verifier/ folder when the trial starts, so a trial with no reward is
    listed too. A `verifier` folder deeper down is not a trial: the grader keeps the run's drive under
    the trial's own verifier/, and that drive may hold a folder of that name."""
    found = {p.parent for pattern in ("*/verifier", "*/*/verifier") for p in job_dir.glob(pattern) if p.is_dir()}
    return sorted(t for t in found if "verifier" not in t.relative_to(job_dir).parts)


def _json_object(path: Path) -> dict | None:
    """A JSON file's object, or None when it cannot be read or holds something else."""
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _ungraded_reason(verifier: Path) -> str:
    """Why a trial has no reward: what the verifier's test.sh wrote, else that no grade was written."""
    try:
        detail = json.loads((verifier / "grading_error.json").read_text()).get("detail")
    except (OSError, ValueError, AttributeError):
        detail = None
    return str(detail) if detail else "no reward.json: the grade did not run or did not finish"


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="cb", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("compile", help="turn a task file into a world folder (<task>/build)")
    p.add_argument("task_dir", type=Path, help="the folder holding task.manifest.json")
    p.add_argument("--build-dir", type=Path, help="where to write the world folder (default <task_dir>/build)")
    p.set_defaults(func=cmd_compile)

    p = sub.add_parser("check", help="check a task before it runs: the task file, then every static check")
    p.add_argument("tasks", type=Path, nargs="+", help="task folders (or their task.manifest.json)")
    p.add_argument(
        "--level",
        choices=("manifest", "static"),
        default="static",
        help="manifest: the task file only; static (default): every check",
    )
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("package", help="package compiled tasks as Harbor tasks")
    p.add_argument("task_dirs", type=Path, nargs="+", help="task folders, each holding task.manifest.json")
    p.add_argument("--out", type=Path, required=True, help="where each <slug>/ package is written")
    p.add_argument(
        "--base-image", help="the Harbor base image the package builds on (default coworker-bench-base:local)"
    )
    p.add_argument(
        "--agent-image", help="the agent's image, which the package's `main` is (default coworker-bench-agent:local)"
    )
    p.add_argument(
        "--grader-image", help="the verifier's image the package builds on (default coworker-bench-grader:local)"
    )
    p.add_argument("--compile", action="store_true", help="compile each task first")
    p.add_argument("--timeout", type=int, help="loop timeout in seconds (requires --compile)")
    p.add_argument("--snapshot", help="the label each package records, such as v1.0.0 (default: this commit)")
    p.set_defaults(func=cmd_package)

    p = sub.add_parser("run", help="run a packaged task with Harbor")
    p.add_argument("package", type=Path, help="a package folder written by `package`")
    p.add_argument(
        "--agent",
        default=LOOP_AGENT,
        help=f"the agent under test: `{LOOP_AGENT}` (default) is the reference loop; any other value "
        "is passed to Harbor's -a as given, a Harbor agent name (claude-code) or an import "
        "path (my_agent:MyAgent, its folder on PYTHONPATH); `oracle` is the same as --oracle",
    )
    p.add_argument("--model", help="model under test (default: the task's own, else " + AGENT_MODEL + ")")
    p.add_argument(
        "--oracle",
        action="store_true",
        help="play the task's gold answer instead of an agent (the package needs a solution/ folder)",
    )
    p.add_argument("-k", "--attempts", type=int, default=1, help="trials per task")
    p.add_argument(
        "--jobs-dir",
        type=Path,
        default=Path("~/harbor-jobs"),
        help="where Harbor writes its job folders (default ~/harbor-jobs)",
    )
    p.add_argument("--dry-run", action="store_true", help="print the command only")
    p.add_argument("--no-preflight", action="store_true", help="skip the model check that runs first")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("preflight", help="check that every model a run calls answers (keys, names)")
    p.add_argument(
        "--agent",
        default=LOOP_AGENT,
        help=f"the agent under test; anything but `{LOOP_AGENT}` is not probed, only the coworkers and the judge",
    )
    p.add_argument("--model", default=AGENT_MODEL, help=f"model under test (default {AGENT_MODEL})")
    p.add_argument("--oracle", action="store_true", help="check only the judge, as an oracle run would")
    p.add_argument(
        "--base-image",
        default="coworker-bench-base:local",
        help="the world's image, where the coworker probe runs (default coworker-bench-base:local)",
    )
    p.add_argument(
        "--agent-image",
        default="coworker-bench-agent:local",
        help="the agent's image, where the agent probe runs (default coworker-bench-agent:local)",
    )
    p.set_defaults(func=cmd_preflight)

    p = sub.add_parser("grade", help="grade a run's final snapshot against its task")
    p.add_argument("build_dir", type=Path, help="the task's compiled build (task.manifest.json beside it)")
    p.add_argument("--snapshot", type=Path, help="default <build_dir>/final_snapshot.tar.gz")
    p.add_argument("--task", type=Path, help="the task file (default <build_dir>/../task.manifest.json)")
    p.add_argument("--json", action="store_true", help="print the grade as JSON")
    p.set_defaults(func=cmd_grade)

    p = sub.add_parser("health", help="judge coworker run health on a finished run; never changes its grade")
    p.add_argument("build_dir", type=Path, help="the task's compiled build (task.manifest.json beside it)")
    p.add_argument("--snapshot", type=Path, help="default <build_dir>/final_snapshot.tar.gz")
    p.add_argument("--task", type=Path, help="the task file (default <build_dir>/../task.manifest.json)")
    p.add_argument("--out", type=Path, help="the record to write (default run-health-posthoc.json beside the snapshot)")
    p.add_argument("--model", help="the judge model (default the grade judge's)")
    p.add_argument("--json", action="store_true", help="print the record as JSON")
    p.set_defaults(func=cmd_health)

    p = sub.add_parser(
        "gold",
        help="replay the gold leaf and every fork leaf, and compare each with its `expected`",
        description="Plays every leaf of the task's goldExecution in a booted world (the world "
        "image's /app), grades each final snapshot as `grade` does, and exits non-zero "
        "when the gold does not pass or a fork's verdict or set of failed checks "
        "differs from its declared `expected` / `failedChecks`. The replay runs the "
        "task's own container_setup.sh and gold code calls, so run it only on a task "
        "you trust, in a container (it refuses to run outside one without "
        "--i-trust-this-task) or a throwaway VM.",
    )
    p.add_argument("task_dir", type=Path, help="the folder holding task.manifest.json")
    p.add_argument(
        "--no-judge",
        action="store_true",
        help="call no model and need no key: replay and check run health only; the judge-graded "
        "checks are reported as not run and a leaf's verdict and failedChecks are not compared",
    )
    p.add_argument("--leaf", action="append", metavar="ID", help="replay only this leaf (repeatable)")
    p.add_argument("--work-root", type=Path, help="keep each leaf's build, world log and snapshot here")
    p.add_argument(
        "--i-trust-this-task",
        dest="trusted",
        action="store_true",
        help="run outside a container. The replay runs the task's own container_setup.sh and gold "
        "code calls, so outside a container they run on this machine as you (or as root); give "
        "this only for a task you trust",
    )
    p.set_defaults(func=cmd_gold)

    p = sub.add_parser("results", help="list the verdict and reward of every trial in a Harbor job")
    p.add_argument("job_dir", type=Path, help="a Harbor job folder, or a folder of them")
    p.set_defaults(func=cmd_results)

    from coworker_bench.desktop.main import add_options as add_desktop_options

    p = sub.add_parser(
        "desktop",
        help="play tasks yourself, in the agent's seat, in a browser on this machine",
        description="Serves the desktop on 127.0.0.1: a laptop with the seat's mail, chat, calendar and "
        "files, and the seat's papers beside it. Each day runs in a container of the world image, is "
        "saved when you end it, and is graded as an agent's run is.",
    )
    add_desktop_options(p)
    p.set_defaults(func=cmd_desktop)

    # The image verbs are build.py's own: its option lists are reused here, so a flag added there
    # (like --platform) is accepted here without a second copy.
    from coworker_bench.harbor.build import add_contents_options, add_image_options

    p = sub.add_parser("image", help="build a Harbor image (base, agent or grader), or check its file list")
    image = p.add_subparsers(dest="what", required=True)
    add_image_options(image.add_parser("build", help="stage the context and docker build a Harbor image"))
    add_contents_options(image.add_parser("contents", help="regenerate or check an image's file list"))
    return ap


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
