"""Write a native Harbor task directory from a compiled Coworker Bench task.

    cb package <task_dir>... --out <out_root> [--base-image IMAGE]
                                [--agent-image IMAGE] [--grader-image IMAGE] [--compile]

The package is what Harbor reads and carries no reference back to this repo:

    <slug>/
      README.md (the scenario, for a reader), task.toml, instruction.md, task.manifest.json (the task file)
      environment/
        Dockerfile            the agent's container (Harbor's `main`): the agent image alone
        world.Dockerfile      the world service: the base image plus environment/world/
        docker-compose.yaml   runs `world` beside `main`; `main` reaches it only at http://world:8080/mcp/
        world/                the world, named for what each file holds (WORLD_FILES, SEED_DIRS)
          apps.json  coworkers.json  coworkers.oracle.json  access.json
          seed/files/  seed/<app>/  ...       the shared drive and one folder per app
      solution/               the gold leaf for `harbor run -a oracle`, when the manifest has one
        solve.sh  script.json
      tests/                  the verifier, its own container
        Dockerfile  test.sh  checks.json  judge_instructions.md
        seed/files/           the shared drive before the run, the baseline for the file delta

Each container sees only its own part. The world image carries the world and nothing of the agent.
The agent's image carries nothing of the task: instruction.md holds its whole opening prompt. The
verifier gets the checks (the task file without its gold runs), the judge's brief and the seed
drive. The images are built from docker/harbor-base.Dockerfile, harbor-agent.Dockerfile and
harbor-grader.Dockerfile.

The world's boot reads the compiled layout under /app/world, so world.Dockerfile copies each file
and folder of `environment/world/` to its compiled path, one COPY line each.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]

from coworker_bench.compiler import BUILD_MARKER, compile_task, is_compiled  # noqa: E402
from coworker_bench.compiler.assets import symlink_error, symlinks_in  # noqa: E402
from coworker_bench.compiler.gold_execution import (  # noqa: E402
    GoldContractError,
    lower_gold_execution,
    provisioned_gold_tools,
    validate_gold_tool_names,
)
from coworker_bench.compiler.gold_leaves import prepare_leaf  # noqa: E402
from coworker_bench.environment.utils.coworker_model import VCA_EFFORTS  # noqa: E402
from coworker_bench.grader.inputs import CHECKS_FILE_NAME, project_checks_file  # noqa: E402
from coworker_bench.grader.judge import INSTRUCTIONS_PATH as JUDGE_INSTRUCTIONS  # noqa: E402
from coworker_bench.harbor.images import DEFAULT_AGENT_IMAGE, DEFAULT_GRADER_IMAGE  # noqa: E402
from coworker_bench.harbor.readme import scenario_readme  # noqa: E402
from coworker_bench.provider_env import PROVIDER_ENV, provider_env  # noqa: E402
from coworker_bench.task import tool_catalog  # noqa: E402
from coworker_bench.task.loader import load_manifest  # noqa: E402
from coworker_bench.versions import (  # noqa: E402
    AGENT_MODEL,
    DEFAULT_LOOP_TIMEOUT_SEC,
    JUDGE_MODEL,
    PACKAGE_FORMAT_VERSION,
    VCA_MODEL,
    VCA_REASONING_EFFORT,
)

TEMPLATES = Path(__file__).resolve().parent / "templates"
# The tag src/coworker_bench/harbor/build.py builds.
DEFAULT_BASE_IMAGE = "coworker-bench-base:local"
MANIFEST_NAME = "task.manifest.json"
SCRIPT_NAME = "script.json"
# environment/world/, file by file: (path in the compiled build, path in the package).
WORLD_FILES = (
    ("mcp_config.json", "apps.json"),
    ("coordinator_state/config/config.json", "coworkers.json"),
    ("coordinator_state/fs_tenancy.json", "access.json"),
    ("container_setup.sh", "container_setup.sh"),  # only a task that has one
)
# The seed: the shared drive, the chat history, and each app's own data (seed_appsdata/<app>).
SEED_DIRS = (("seed_filesystem", "seed/files"), ("chat_seed", "seed/chat"))
APPS_SEED_DIR = "seed_appsdata"
# The gold world's coordinator config; the world boots it when CB_WORLD_GOLD is set.
ORACLE_WORLD_CONFIG = ("gold/coordinator_config.json", "coworkers.oracle.json")
WORLD_IMAGE_DIR = "/app/world"
# tests/Dockerfile puts the package's copy of the judge's brief over this path.
JUDGE_INSTRUCTIONS_IMAGE_PATH = "/app/src/coworker_bench/grader/judge_instructions.md"
# A slug is used in directory names, an image tag and a TOML string.
SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,120}$")
# Top-level names in a compiled build that no container reads: run artifacts, compile-side records,
# and the target agent's inputs (the reference agent writes those into `main` at run time). A file
# with the same name deeper in the build is task content and ships.
BUILD_EXCLUDES = (
    "final_snapshot.tar.gz",
    "trajectory.json",
    "_grade",
    "__pycache__",
    "task.json",
    "vca_prompts.json",
    "orchestrator_config.json",
    "initial_messages.json",
    "agent_config.json",
    "orchestrator_extra_args.json",
    BUILD_MARKER,
)
# The agent timeout is the loop timeout plus this grace, which covers the loop stopping its last call,
# writing its trajectory and posting how it ended (one request of at most 30 s). The final snapshot
# waits for work in flight during Harbor's collect step, which has its own timeout in task.toml
# (see test_lifecycle_budgets.py).
AGENT_TIMEOUT_GRACE_SEC = 300
# For a build that carries no max_steps.
DEFAULT_MAX_STEPS = 200


SEED_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}")


class PackageError(ValueError):
    """The task directory cannot be packaged as given; the message says what is missing."""


@dataclass(frozen=True)
class Package:
    slug: str
    out_dir: Path
    files: int
    checks: int
    gold_leaf: str | None


def render_package(
    task_dir: Path,
    out_root: Path,
    *,
    base_image: str = DEFAULT_BASE_IMAGE,
    agent_image: str = DEFAULT_AGENT_IMAGE,
    grader_image: str = DEFAULT_GRADER_IMAGE,
    hub_org: str = "coworker-bench",
    snapshot: str | None = None,
) -> Package:
    """Write `<out_root>/<slug>/` from a compiled task dir; the slug is the task dir's name."""
    task_dir = Path(task_dir).resolve()
    slug = task_dir.name
    if not SLUG_RE.match(slug):
        raise PackageError(f"not a task slug: {slug!r}")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", hub_org):
        raise PackageError("hub_org must contain only lowercase letters, digits and hyphens")
    for name, image in (("base_image", base_image), ("agent_image", agent_image), ("grader_image", grader_image)):
        if not image.strip() or any(c.isspace() or c in "'\"" for c in image):
            raise PackageError(f"{name} must be an image reference without whitespace or quotes")
    if snapshot is not None and (not snapshot.strip() or not snapshot.isprintable()):
        raise PackageError("snapshot must be a non-empty label without line breaks or control characters")
    build = task_dir / "build"
    if not is_compiled(build):
        raise PackageError(f"no compiled build at {build}; compile first (--compile)")
    manifest_path = task_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise PackageError(f"no {MANIFEST_NAME} in {task_dir}")

    out_root = Path(out_root).resolve()
    out = (out_root / slug).resolve()
    if out.parent != out_root:
        raise PackageError(f"refusing to write outside {out_root}: {out}")

    task = load_manifest(manifest_path)
    manifest = task.model_dump(mode="json", by_alias=True, exclude_none=True)
    checks = manifest.get("checks") or []
    agent_cfg = json.loads((build / "agent_config.json").read_text(encoding="utf-8"))
    loop_timeout = int(agent_cfg.get("agent_config_values", {}).get("timeout", DEFAULT_LOOP_TIMEOUT_SEC))
    run_defaults = manifest.get("runDefaults") or {}
    # The reference agent reads these from `main`'s env; Harbor's `-m` and `--ak` still win. The model
    # is the one the build was compiled with, else runDefaults.model, else the default.
    orchestrator_path = build / "orchestrator_config.json"
    compiled = json.loads(orchestrator_path.read_text(encoding="utf-8")) if orchestrator_path.is_file() else {}
    agent_model = compiled.get("model") or run_defaults.get("model") or AGENT_MODEL
    max_steps = int(agent_cfg.get("agent_config_values", {}).get("max_steps", DEFAULT_MAX_STEPS))
    extra_args_path = build / "orchestrator_extra_args.json"
    extra_args = json.loads(extra_args_path.read_text(encoding="utf-8")) if extra_args_path.is_file() else {}
    extra_args_json = json.dumps(extra_args, separators=(",", ":"), ensure_ascii=False)
    for name, value in (("runDefaults.model", agent_model), ("agentExtraArgs", extra_args_json)):
        if "${" in value:  # Harbor expands ${NAME} in env values; the task's text must reach the agent as written
            raise PackageError(f"{name} contains '${{', which Harbor would expand in task.toml")
    solution = gold_solution(task)
    snapshot = snapshot or _git_snapshot()
    # CB_VCA_MODEL and CB_JUDGE_MODEL set at packaging choose the model and its forwarded variables.
    vca_model = os.environ.get("CB_VCA_MODEL", "").strip() or VCA_MODEL
    judge_model = os.environ.get("CB_JUDGE_MODEL", "").strip() or JUDGE_MODEL
    # CB_VCA_REASONING_EFFORT, else the effort compiled into the coworkers' call args, else the default.
    cfg_path = build / "coordinator_state" / "config" / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    authored_efforts = {
        args["reasoning_effort"]
        for actor in (cfg.get("agents") or {}).values()
        if isinstance(actor, dict)
        and (h := actor.get("vca_harness_config"))
        and "reasoning_effort" in (args := h.get("orchestrator_extra_args") or {})
    }
    if len(authored_efforts) > 1:
        raise PackageError(
            "the build's coworkers do not agree on reasoning_effort: " + ", ".join(sorted(authored_efforts))
        )
    try:
        vca_effort_env = os.environ.get("CB_VCA_REASONING_EFFORT", "").strip().lower()
        vca_effort = vca_effort_env or str(next(iter(authored_efforts), "")).strip().lower() or VCA_REASONING_EFFORT
        if vca_effort not in VCA_EFFORTS:
            raise ValueError(f"CB_VCA_REASONING_EFFORT={vca_effort!r} is not one of {', '.join(VCA_EFFORTS)}")
    except ValueError as e:
        raise PackageError(str(e)) from e
    # ReferenceAgent passes the agent's own variables, so the package does not declare them.
    all_provider_env = sorted({n for names in PROVIDER_ENV.values() for n in names})
    try:
        for model in (agent_model, vca_model, judge_model):
            provider_env(model)
    except ValueError as e:
        raise PackageError(str(e)) from None
    fields = {
        "slug": slug,
        "hub_org": hub_org,
        "snapshot": snapshot,
        "base_image": base_image,
        "agent_image": agent_image,
        "grader_image": grader_image,
        # free text inside task.toml values, written as TOML strings
        "description_toml": toml_string(_brief(manifest)),
        "category_toml": toml_string("living-world"),
        "snapshot_toml": toml_string(snapshot),
        "agent_timeout": loop_timeout + AGENT_TIMEOUT_GRACE_SEC,
        "loop_timeout": loop_timeout,
        "package_format": PACKAGE_FORMAT_VERSION,
        "agent_model": agent_model,
        "agent_model_toml": toml_string(agent_model),
        "max_steps": max_steps,
        "agent_extra_args_toml": toml_string(extra_args_json),
        "n_checks": len(checks),
        "judge_model": judge_model,
        "vca_model": vca_model,
        "vca_effort": vca_effort,
        "world_env": _env_lines(all_provider_env, toml=False),
        "judge_env": _env_lines(all_provider_env, toml=True),
    }

    # build beside the destination and swap in, so a failure leaves the last good package
    final = out
    out_root.mkdir(parents=True, exist_ok=True)
    out = out_root / f".{slug}.{uuid.uuid4().hex}.new"
    out.mkdir()
    try:
        pkg = _write_package(task, build, out, fields, checks, solution)
        _swap_in(out, final)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    return Package(slug=slug, out_dir=final, files=pkg.files, checks=pkg.checks, gold_leaf=pkg.gold_leaf)


def _build_ignore(build: Path):
    """A copytree `ignore` that drops BUILD_EXCLUDES and bytecode at the top of `build` only."""

    def ignore(directory: str, names: list[str]) -> set[str]:
        if Path(directory) != build:
            return set()
        return {n for n in names if n in BUILD_EXCLUDES or n.endswith(".pyc")}

    return ignore


def _swap_in(stage: Path, final: Path) -> None:
    """Replace `final` with `stage`, restoring `final` if the rename fails."""
    backup = None
    if final.exists():
        backup = final.parent / f".{final.name}.{uuid.uuid4().hex}.old"
        final.rename(backup)
    try:
        stage.rename(final)
    except BaseException:
        if backup is not None:
            backup.rename(final)
        raise
    if backup is not None:
        shutil.rmtree(backup, ignore_errors=True)


def _write_package(task, build: Path, out: Path, fields: dict, checks: list, solution) -> Package:
    manifest = task.model_dump(mode="json", by_alias=True, exclude_none=True)
    slug = fields["slug"]
    env = out / "environment"
    # the world, without the grading contract
    layout = _stage_world(build, env / "world")
    if solution is not None:
        _write_gold_world(task, build, env / "world" / ORACLE_WORLD_CONFIG[1])
        layout.append(ORACLE_WORLD_CONFIG)
    fields["world_copy_lines"] = "\n".join(copy_line(env / "world", c, p) for c, p in layout)
    fields["judge_instructions_image_path"] = JUDGE_INSTRUCTIONS_IMAGE_PATH
    _render("main.Dockerfile", env / "Dockerfile", fields)
    _render("world.Dockerfile", env / "world.Dockerfile", fields)
    _render("docker-compose.yaml", env / "docker-compose.yaml", fields)

    tests = out / "tests"
    tests.mkdir()
    # The task file less what no grade reads; run health and the judge's world summary read the rest.
    (tests / CHECKS_FILE_NAME).write_text(json.dumps(project_checks_file(manifest), indent=2) + "\n", encoding="utf-8")
    shutil.copy(JUDGE_INSTRUCTIONS, tests / JUDGE_INSTRUCTIONS.name)
    shutil.copytree(build / "seed_filesystem", tests / "seed" / "files", symlinks=True)  # links refused in _stage_world
    _render("tests.Dockerfile", tests / "Dockerfile", fields)
    _copy_executable(TEMPLATES / "test.sh", tests / "test.sh")

    # The oracle runs solve.sh in the agent's container, which needs the opening prompt and loop
    # config the reference agent would write at run time.
    if solution is not None:
        (out / "solution").mkdir()
        agent_cfg = json.loads((build / "agent_config.json").read_text(encoding="utf-8"))
        script = {
            **solution,
            "agentConfig": agent_cfg,
            "initialMessages": json.loads((build / "initial_messages.json").read_text(encoding="utf-8")),
        }
        (out / "solution" / SCRIPT_NAME).write_text(json.dumps(script, indent=2) + "\n", encoding="utf-8")
        _copy_executable(TEMPLATES / "solve.sh", out / "solution" / "solve.sh")

    (out / "instruction.md").write_text(instruction_text(build), encoding="utf-8")
    # At the root so no container receives it: Harbor uploads only solution/ into main and builds
    # environment/ and tests/ as their own contexts. The grader reads its projection in tests/.
    (out / MANIFEST_NAME).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    _render("task.toml", out / "task.toml", fields)
    (out / "README.md").write_text(scenario_readme(manifest), encoding="utf-8")

    return Package(
        slug=slug,
        out_dir=out,
        files=sum(1 for p in out.rglob("*") if p.is_file()),
        checks=len(checks),
        gold_leaf=None if solution is None else solution["leaf"],
    )


def _env_lines(names: list[str], *, toml: bool) -> str:
    """`NAME = "${NAME:-}"` (task.toml) or `NAME: "${NAME:-}"` (compose) for each distinct name."""
    unique = list(dict.fromkeys(names))
    if toml:
        return "\n".join(f'{name} = "${{{name}:-}}"' for name in unique)
    return "\n".join(f'      {name}: "${{{name}:-}}"' for name in unique)


def gold_solution(task) -> dict[str, Any] | None:
    """The gold leaf as the oracle plays it, or None when the task has no goldExecution."""
    execution = task.goldExecution
    if execution is None:
        return None
    # the oracle plays these calls in the world
    try:
        validate_gold_tool_names(execution, provisioned_gold_tools(task, tool_catalog.known_tool_names()))
    except GoldContractError as exc:
        raise PackageError(f"solution/ would call a tool the world does not serve: {exc}") from exc
    gold_id = next(leaf.id for leaf in execution.leaves if leaf.kind == "gold")
    lowered = next(leaf for leaf in lower_gold_execution(execution) if leaf.name == gold_id)
    return {
        "leaf": gold_id,
        "expected": next(leaf for leaf in execution.leaves if leaf.id == gold_id).expected.model_dump(mode="json"),
        "scriptedCoworkers": sorted(lowered.coworkers),
        "target": lowered.target,
    }


def _stage_world(build: Path, world: Path) -> list[tuple[str, str]]:
    """Copy the build's world into `world` and return the (compiled path, package path) of each entry, in COPY order.

    A build file that is neither placed nor in BUILD_EXCLUDES is refused, since the image would silently lack it."""
    # a hand-made build can hold links that compile would have refused
    every = (*(compiled for compiled, _ in (*WORLD_FILES, *SEED_DIRS)), APPS_SEED_DIR)
    if links := symlinks_in(build, every):
        raise PackageError(symlink_error(build, links))
    apps_root = build / APPS_SEED_DIR
    apps = sorted(p.name for p in apps_root.iterdir()) if apps_root.is_dir() else []
    # each name lands in a COPY instruction
    if bad := [app for app in apps if not SEED_NAME.fullmatch(app)]:
        raise PackageError(f"app seed folder names must be letters, digits, '.', '_' or '-': {bad!r}")
    taken = {packaged.split("/")[1] for _, packaged in SEED_DIRS}
    if clash := sorted(taken & set(apps)):
        raise PackageError(f"an app seed named {clash} would sit where the package puts the shared drive or chat")
    layout = [*WORLD_FILES, *SEED_DIRS, *((f"{APPS_SEED_DIR}/{app}", f"seed/{app}") for app in apps)]
    layout = [(compiled, packaged) for compiled, packaged in layout if (build / compiled).exists()]
    placed = tuple(compiled for compiled, _ in layout)
    skip = _build_ignore(build)
    stray = sorted(
        rel
        for rel in (p.relative_to(build).as_posix() for p in build.rglob("*") if p.is_file())
        if not any(rel == c or rel.startswith(c + "/") for c in placed) and not skip(str(build), [rel.split("/")[0]])
    )
    if stray:
        raise PackageError(f"the build holds files the package does not place in environment/world/: {stray}")
    for compiled, packaged in layout:
        src, dest = build / compiled, world / packaged
        if src.is_dir():
            shutil.copytree(src, dest, ignore=skip, symlinks=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dest)
    return layout


def copy_line(world: Path, compiled: str, packaged: str) -> str:
    """The world.Dockerfile line that copies `world/<packaged>` to its compiled path."""
    slash = "/" if (world / packaged).is_dir() else ""
    # the JSON form keeps path characters from being read as Dockerfile syntax
    return "COPY " + json.dumps([f"world/{packaged}{slash}", f"{WORLD_IMAGE_DIR}/{compiled}{slash}"])


def _write_gold_world(task, build: Path, dest: Path) -> None:
    """The gold suite's coordinator config, from the same prepare_leaf the gold suite runs."""
    gold_id = next(leaf.id for leaf in task.goldExecution.leaves if leaf.kind == "gold")
    gold = next(leaf for leaf in lower_gold_execution(task.goldExecution) if leaf.name == gold_id)
    with tempfile.TemporaryDirectory(prefix="coworker-bench-gold-world-") as scratch:
        patched = prepare_leaf(build, Path(scratch), gold, invoke_delay=1)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(patched / "coordinator_state" / "config" / "config.json", dest)


_TOML_SHORT_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def toml_string(value: str) -> str:
    """`value` as a one-line TOML basic string, quotes included.

    json.dumps writes an emoji as a UTF-16 surrogate pair, which TOML rejects, so every character is
    written as itself except the quote, the backslash and control characters."""
    out = []
    for ch in value:
        if ch in _TOML_SHORT_ESCAPES:
            out.append(_TOML_SHORT_ESCAPES[ch])
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            out.append(f"\\u{ord(ch):04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


# instruction.md puts this between the system prompt and the kick-start; split_instruction in agent.py cuts on it.
KICK_START_MARKER = "<!-- kick-start -->"


# Ends the kick-start when the task has a system prompt, so an agent with its own shell does not
# look for the world's files in its own container.
FILESYSTEM_NOTE = (
    "Note: `/filesystem/`, your seat folder included, is the world's, not this container's. "
    "Read it with the world's filesystem tools (`filesystem_server_*`) and change files through the "
    "world's tools that write them (for example `code_execution_server_*`)."
)


def instruction_text(build: Path) -> str:
    """instruction.md: the compiled opening prompt.

    With a system prompt: the system turn, the marker, the kick-start and the filesystem note.
    `split_instruction` inverts this. A task with `agentInstructions` has no system turn, and its
    text is the file as written."""
    messages = json.loads((build / "initial_messages.json").read_text(encoding="utf-8"))
    system = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
    brief = next((m.get("content", "") for m in messages if m.get("role") == "user"), "")
    if not system:
        return brief
    brief = brief.rstrip() + "\n\n" + FILESYSTEM_NOTE
    return system + "\n\n" + KICK_START_MARKER + "\n\n" + brief + "\n"


def _brief(manifest: dict) -> str:
    """The short description for task.toml: the task's title."""
    return str(manifest.get("title", "")).strip()


def _git_snapshot() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "--short=9", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _render(template: str, dest: Path, fields: dict) -> None:
    dest.write_text((TEMPLATES / template).read_text(encoding="utf-8").format(**fields), encoding="utf-8")


def _copy_executable(src: Path, dest: Path) -> None:
    shutil.copy(src, dest)
    dest.chmod(0o755)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("task_dirs", type=Path, nargs="+", help="task directories (each with task.manifest.json)")
    parser.add_argument("--out", type=Path, required=True, help="where the <slug>/ packages are written")
    parser.add_argument("--base-image", default=DEFAULT_BASE_IMAGE)
    parser.add_argument("--agent-image", default=DEFAULT_AGENT_IMAGE)
    parser.add_argument("--grader-image", default=DEFAULT_GRADER_IMAGE)
    parser.add_argument("--hub-org", default="coworker-bench")
    parser.add_argument("--compile", action="store_true", help="compile each task before packaging")
    parser.add_argument("--timeout", type=int, help="loop timeout in seconds (requires --compile)")
    parser.add_argument(
        "--snapshot", help="the label each package records, such as a release version (default: this commit)"
    )
    args = parser.parse_args(argv)
    if args.timeout is not None and (not args.compile or args.timeout <= 0):
        parser.error("--timeout requires --compile and a positive number of seconds")
    failed = 0
    for task_dir in args.task_dirs:
        try:
            if args.compile:
                run_config = {"limits": {"timeout": args.timeout}} if args.timeout is not None else None
                compile_task(task_dir, run_config=run_config, validate_gold=False)
            pkg = render_package(
                task_dir,
                args.out,
                base_image=args.base_image,
                agent_image=args.agent_image,
                grader_image=args.grader_image,
                hub_org=args.hub_org,
                snapshot=args.snapshot,
            )
        except Exception as exc:  # noqa: BLE001 - one bad task must not stop a catalog export
            failed += 1
            print(f"FAIL {task_dir.name}: {exc}", file=sys.stderr)
            continue
        print(f"ok   {pkg.slug}: {pkg.files} files, {pkg.checks} checks, gold={pkg.gold_leaf or '-'}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
