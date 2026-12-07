"""Replay a task's gold leaf and every fork leaf in a booted world, and check each against `expected`.

    cb gold tasks/my-task                # replay, grade with the judge, compare
    cb gold tasks/my-task --no-judge     # replay and check only what needs no key

The gold leaf must be PASS with no failed check. A fork must get its declared overall and, when the
judge ran, fail exactly its `failedChecks`. With `--no-judge` only the replay and run health are
checked (a leaf that expects VOID must be VOID, any other must not be).

The replay runs where the world runs: the image's /app (`CB_APP_ROOT` moves it) and fresh /filesystem
and /.apps_data for each leaf. Exit codes: 0 every leaf matches, 1 one does not, 2 it cannot run.

The replay runs the task's own container_setup.sh and scripted code calls, so it is for tasks you
trust and runs only in a container unless `--i-trust-this-task` is given.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from coworker_bench.compiler import compile_task
from coworker_bench.compiler.gold_execution import lower_gold_execution
from coworker_bench.compiler.gold_leaves import Leaf, prepare_leaf
from coworker_bench.environment.coordinator.lifecycle import FINALIZE_SECONDS
from coworker_bench.task.loader import load_manifest
from coworker_bench.versions import DEFAULT_LOOP_TIMEOUT_SEC

APP_ROOT_ENV = "CB_APP_ROOT"
WORLD_ROOTS = ("/filesystem", "/.apps_data")
SNAPSHOT_NAME = "final_snapshot.tar.gz"
INVOKE_DELAY_SECONDS = 1
BOOT_TIMEOUT_SECONDS = 300
FINALIZE_TIMEOUT_SECONDS = FINALIZE_SECONDS + 15
STOP_TIMEOUT_SECONDS = 10
# Past the build's loop timeout plus this, the scripted agent is stuck.
AGENT_GRACE_SECONDS = 300
NOT_RUN = "not run (judge-graded)"
TRUST_FLAG = "--i-trust-this-task"
TRUST_HELP = (
    "run outside a container. The replay runs the task's own container_setup.sh and gold code "
    "calls, so outside a container they run on this machine as you (or as root); give this only "
    "for a task you trust"
)
# Files Docker and Podman leave at the container root.
CONTAINER_MARKERS = ("/.dockerenv", "/run/.containerenv")


class CannotReplay(RuntimeError):
    """The replay could not run, as opposed to a leaf that ran and got the wrong verdict."""


@dataclass(frozen=True)
class Expected:
    """What the task declares a leaf gets."""

    leaf: str
    kind: str
    overall: str
    failed_checks: frozenset[str]


@dataclass
class Observed:
    """What one replayed leaf got. `overall` and `failed_checks` are None when the judge did not run."""

    health: str  # the run-health verdict: OK, VOID or unknown
    health_reasons: list[str] = field(default_factory=list)
    overall: str | None = None
    failed_checks: frozenset[str] | None = None
    ungradeable: list[str] = field(default_factory=list)


@dataclass
class LeafReport:
    expected: Expected
    observed: Observed | None = None
    mismatches: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and not self.mismatches


def expectations(task, only: Iterable[str] | None = None) -> list[Expected]:
    """Every leaf the task declares with what it expects, in the order declared."""
    execution = task.goldExecution
    if execution is None:
        raise CannotReplay("the task has no goldExecution, so there is nothing to replay")
    wanted = set(only or ())
    known = {leaf.id for leaf in execution.leaves}
    if wanted - known:
        raise CannotReplay(f"no such leaf: {sorted(wanted - known)}; the task has {sorted(known)}")
    return [
        Expected(leaf.id, leaf.kind, leaf.expected.overall, frozenset(leaf.expected.failedChecks))
        for leaf in execution.leaves
        if not wanted or leaf.id in wanted
    ]


def compare(expected: Expected, observed: Observed) -> list[str]:
    """Every way `observed` differs from `expected`; empty when the leaf got what it declares."""
    problems: list[str] = []
    if observed.health == "unknown":
        problems.append("run health could not tell whether the world ran: " + "; ".join(observed.health_reasons))
    elif (observed.health == "VOID") != (expected.overall == "VOID"):
        problems.append(
            f"expected {expected.overall}, but run health is {observed.health}"
            + (": " + "; ".join(observed.health_reasons) if observed.health_reasons else "")
        )
    if observed.overall is None:
        return problems
    if observed.overall != expected.overall:
        problems.append(f"expected {expected.overall}, got {observed.overall}")
    if observed.ungradeable:
        problems.append(f"checks the judge could not decide: {sorted(observed.ungradeable)}")
    if observed.failed_checks is not None and observed.overall != "VOID":
        missing = sorted(expected.failed_checks - observed.failed_checks)
        extra = sorted(observed.failed_checks - expected.failed_checks)
        if missing:
            problems.append(f"expected to fail but passed: {missing}")
        if extra:
            problems.append(f"failed but not in failedChecks: {extra}")
    return problems


def app_root() -> Path:
    root = Path(os.environ.get(APP_ROOT_ENV) or "/app")
    if not (root / "runtimes" / "environment").is_dir():
        raise CannotReplay(
            f"{root} is not a staged world image (no runtimes/environment). The replay boots the world, "
            f"so run it where the world runs, or point {APP_ROOT_ENV} at the staged /app."
        )
    return root


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _can_isolate_roots() -> bool:
    """Root, with `unshare` and the right to use it. A container without CAP_SYS_ADMIN has neither a private mount namespace nor `mount`."""
    if not shutil.which("unshare") or os.geteuid() != 0:
        return False
    probe = subprocess.run(["unshare", "-m", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return probe.returncode == 0


def in_container() -> bool:
    """Whether this process runs in a container."""
    return any(Path(marker).exists() for marker in CONTAINER_MARKERS) or bool(os.environ.get("container"))  # noqa: SIM112 - container runtimes set it in lower case


def _clear_roots() -> None:
    """Empty the world roots, keeping the roots, after an unisolated leaf."""
    for root in WORLD_ROOTS:
        path = Path(root)
        if not path.is_dir():
            continue
        for child in path.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    child.unlink()


def _in_fresh_roots(argv: Sequence[str], *, trusted: bool = False) -> list[str]:
    """`argv` run with empty private /filesystem and /.apps_data, so no leaf sees another's world.

    Outside a container it is refused unless `trusted`, because the task's container_setup.sh would run
    on this machine. Without root and `unshare` the roots are the machine's own and must start empty,
    since the world's boot wipes them; `replay_build` empties them again after the leaf."""
    if not trusted and not in_container():
        raise CannotReplay(
            "the replay runs the task's own code (its container_setup.sh and its gold code calls), and this "
            "is not a container, so that code would run on this machine as you. Run `gold` in a container "
            f"(src/coworker_bench/check/README.md), or pass {TRUST_FLAG} if you trust this task."
        )
    if _can_isolate_roots():
        mounts = " && ".join(f"mkdir -p {r} && mount -t tmpfs tmpfs {r}" for r in WORLD_ROOTS)
        return ["unshare", "-m", "sh", "-c", f'{mounts} && exec "$@"', "sh", *argv]
    for root in WORLD_ROOTS:
        if Path(root).exists() and any(Path(root).iterdir()):
            raise CannotReplay(
                f"{root} is not empty and the replay cannot isolate it (it needs root and "
                f"`unshare`); run it in a container."
            )
    return list(argv)


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=STOP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def _wait_healthy(proc: subprocess.Popen, url: str) -> None:
    deadline = time.monotonic() + BOOT_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise CannotReplay(f"the world exited with code {proc.returncode} while booting")
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.5)
    raise CannotReplay(f"the world did not report healthy within {BOOT_TIMEOUT_SECONDS}s")


def _agent_timeout(build: Path) -> float:
    """How long the scripted agent may run: the build's loop timeout, plus a grace for its last steps."""
    try:
        values = json.loads((build / "agent_config.json").read_text()).get("agent_config_values") or {}
        loop = float(values.get("timeout") or DEFAULT_LOOP_TIMEOUT_SEC)
    except (OSError, ValueError, AttributeError):
        loop = float(DEFAULT_LOOP_TIMEOUT_SEC)
    return loop + AGENT_GRACE_SECONDS


def _run_agent(argv: list[str], *, cwd: Path, env: dict, timeout: float) -> subprocess.CompletedProcess:
    """Run the scripted agent; raise CannotReplay, its whole process group stopped, if it outlives `timeout`."""
    proc = subprocess.Popen(
        argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(proc)
        proc.communicate()
        raise CannotReplay(f"the scripted agent did not finish within {timeout:.0f}s") from None
    except BaseException:
        _stop(proc)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def replay_build(build: Path, out_dir: Path, *, trusted: bool = False) -> Path:
    """Boot the world from `build`, play the target's script through it, and return the final snapshot."""
    root = app_root()
    src = Path(__file__).resolve().parents[2]
    out_dir.mkdir(parents=True, exist_ok=True)
    logs = out_dir / "world_logs"
    logs.mkdir(exist_ok=True)
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    env = {**os.environ, "PYTHONPATH": str(src)}
    isolated = _can_isolate_roots()
    world_argv = _in_fresh_roots(
        [
            "uv",
            "run",
            "-q",
            "--frozen",
            "--project",
            str(root / "runtimes" / "environment"),
            "uvicorn",
            "coworker_bench.environment.server:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        trusted=trusted,
    )
    world_log = (out_dir / "world.log").open("wb")
    try:
        world = subprocess.Popen(
            world_argv,
            cwd=root,
            stdout=world_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env={**env, "PORT": str(port), "CB_WORLD_DIR": str(build), "CB_WORLD_LOGS": str(logs)},
        )
    except BaseException:
        world_log.close()
        raise
    try:
        _wait_healthy(world, url)
        agent = _run_agent(
            [
                "uv",
                "run",
                "-q",
                "--frozen",
                "python",
                "-m",
                "coworker_bench.agent.main",
                "--trajectory-id",
                "gold",
                "--mcp-gateway-url",
                f"{url}/mcp/",
                "--orchestrator-model",
                "scripted_agent",
                "--initial-messages",
                str(build / "initial_messages.json"),
                "--agent-config",
                str(build / "agent_config.json"),
                "--output",
                str(out_dir / "trajectory.json"),
                "--report-end",
            ],
            cwd=root / "runtimes" / "agent",
            env=env,
            timeout=_agent_timeout(build),
        )
        snapshot = logs / SNAPSHOT_NAME
        if not snapshot.is_file():
            # The script stopped without signing off; the world still writes what it has. A non-zero exit is a crash.
            body = json.dumps({"ended": "crash"}).encode() if agent.returncode else None
            request = urllib.request.Request(
                f"{url}/data/finalize",
                data=body,
                method="POST",
                headers={"Content-Type": "application/json"} if body else {},
            )
            with contextlib.suppress(urllib.error.URLError, OSError):
                urllib.request.urlopen(request, timeout=FINALIZE_TIMEOUT_SECONDS).close()
        if not snapshot.is_file():
            raise CannotReplay(
                "the replay wrote no final snapshot"
                + (f"; the scripted agent exited {agent.returncode}: {agent.stderr[-600:]}" if agent.returncode else "")
            )
        return snapshot
    finally:
        _stop(world)
        world_log.close()
        if not isolated:
            _clear_roots()


Replay = Callable[[Path, Path], Path]


def observe(manifest_path: Path, build: Path, snapshot: Path, *, judge: bool) -> Observed:
    """Grade `snapshot` as `cb grade` does, or with `judge` off read only its run health."""
    from coworker_bench.grader import health
    from coworker_bench.grader.inputs import GradeInputs
    from coworker_bench.grader.run import Run

    inputs = GradeInputs.from_build(build, snapshot, manifest_path)
    if judge:
        from coworker_bench.grader.claude_code import AgentUnavailable
        from coworker_bench.grader.grade import grade

        try:
            result = grade(inputs)
        except AgentUnavailable as e:
            raise CannotReplay(f"no judge to grade with ({e}); pass --no-judge to check without one") from e
        record = result.runHealth or {}
        return Observed(
            health=record.get("verdict", "OK"),
            health_reasons=list(record.get("reasons") or []) + list(record.get("unknown") or []),
            overall=result.overall,
            failed_checks=frozenset(r.id for r in result.checks if r.outcome == "fail"),
            ungradeable=list(result.ungradeable),
        )
    record = health.check(inputs.manifest, Run.open(snapshot))
    return Observed(health=record.verdict, health_reasons=list(record.reasons) + list(record.unknown))


def run_gold(
    task_dir: Path,
    *,
    judge: bool,
    leaves: Iterable[str] | None = None,
    work_root: Path | None = None,
    replay: Replay | None = None,
    trusted: bool = False,
) -> list[LeafReport]:
    """Replay each selected leaf of the task in `task_dir`, grade it, and compare it with its `expected`."""
    replay = replay or functools.partial(replay_build, trusted=trusted)
    manifest_path = task_dir / "task.manifest.json"
    task = load_manifest(manifest_path)
    declared = expectations(task, leaves)
    lowered = {leaf.name: leaf for leaf in lower_gold_execution(task.goldExecution)}
    with contextlib.ExitStack() as stack:
        root = work_root or Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="coworker-bench-gold-")))
        root.mkdir(parents=True, exist_ok=True)
        build = compile_task(task_dir, root / "build")
        reports: list[LeafReport] = []
        for expected in declared:
            report = LeafReport(expected)
            reports.append(report)
            leaf_dir = root / expected.leaf
            try:
                leaf: Leaf = lowered[expected.leaf]
                snapshot = replay(prepare_leaf(build, leaf_dir, leaf, INVOKE_DELAY_SECONDS), leaf_dir)
                report.observed = observe(manifest_path, build, snapshot, judge=judge)
                report.mismatches = compare(expected, report.observed)
            except CannotReplay as e:
                report.error = str(e)
    return reports


def format_reports(reports: Sequence[LeafReport], *, judge: bool) -> str:
    lines = []
    for r in reports:
        e, o = r.expected, r.observed
        head = f"{'ok' if r.ok else 'MISMATCH' if r.error is None else 'ERROR':>8}  {e.leaf} ({e.kind}, expects {e.overall}"
        head += f", fails {sorted(e.failed_checks)})" if e.failed_checks else ")"
        lines.append(head)
        if o is not None:
            got = f"run health {o.health}" + (f", graded {o.overall}" if o.overall else "")
            lines.append(f"          got: {got}")
            if not judge:
                lines.append(f"          judge-graded checks: {NOT_RUN}; verdict and failedChecks not compared")
        lines += [f"          - {m}" for m in r.mismatches]
        if r.error:
            lines.append(f"          - {r.error}")
    bad = sum(1 for r in reports if not r.ok)
    lines.append(
        f"{len(reports) - bad} of {len(reports)} leaves match"
        + ("" if judge else "; judge-graded checks were not run, so this is a partial check")
    )
    return "\n".join(lines)


def exit_code(reports: Sequence[LeafReport]) -> int:
    if any(r.error for r in reports):
        return 2
    return 0 if all(r.ok for r in reports) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cb gold", description=__doc__.split("\n\n")[0])
    ap.add_argument("task_dir", type=Path, help="the folder holding task.manifest.json")
    ap.add_argument(
        "--no-judge",
        action="store_true",
        help="call no model: replay, check run health, and report the judge-graded checks as not run",
    )
    ap.add_argument("--leaf", action="append", metavar="ID", help="replay only this leaf (repeatable)")
    ap.add_argument("--work-root", type=Path, help="keep each leaf's build, world log and snapshot here")
    ap.add_argument(TRUST_FLAG, dest="trusted", action="store_true", help=TRUST_HELP)
    args = ap.parse_args(argv)
    try:
        reports = run_gold(
            args.task_dir, judge=not args.no_judge, leaves=args.leaf, work_root=args.work_root, trusted=args.trusted
        )
    except CannotReplay as e:
        print(f"cannot replay: {e}", file=sys.stderr)
        return 2
    except FileNotFoundError as e:
        print(f"cannot replay: {e}", file=sys.stderr)
        return 2
    print(format_reports(reports, judge=not args.no_judge))
    return exit_code(reports)


if __name__ == "__main__":
    raise SystemExit(main())
