"""compile_task: turn a task file into a world folder (`build/`) the environment boots from.

PYTHONPATH=src uv run python -m coworker_bench.compiler path/to/task
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from coworker_bench.compiler.apps import build_mcp_config
from coworker_bench.compiler.assets import copy_assets
from coworker_bench.compiler.chat import build_chat_seed
from coworker_bench.compiler.coordinator import build_coordinator_state
from coworker_bench.compiler.deliverables import write_deliverables_into_onboarding
from coworker_bench.compiler.fs_tenancy import build_fs_tenancy
from coworker_bench.compiler.mail_directory import write_mail_directory
from coworker_bench.compiler.prompt import build_initial_messages
from coworker_bench.task.loader import load_manifest
from coworker_bench.task.time_model import resolve_time_model
from coworker_bench.versions import AGENT_MODEL, DEFAULT_LOOP_TIMEOUT_SEC, VCA_MODEL

DEFAULT_DELIVERABLES = "hidden"

# How this run is driven, not task properties; the caller may override. `vca` drives the coworker sims.
DEFAULT_RUN = {
    "model": AGENT_MODEL,
    "deliverables": DEFAULT_DELIVERABLES,
    "harness": "loop_agent",
    "limits": {
        "timeout": DEFAULT_LOOP_TIMEOUT_SEC,
        "max_steps": 200,
        "tool_call_timeout": 600,
        "llm_response_timeout": 300,
        "max_text_only_turns": 3,
    },
    "vca": {"loop": "loop_agent", "model": VCA_MODEL, "limits": {"max_steps": 24}},
}


def _write(p: Path, obj) -> None:
    p.write_text(json.dumps(obj, indent=2))


# initial_messages.json is the sentinel: compile always writes it and a build is useless without it.
BUILD_SENTINEL = "initial_messages.json"


def is_compiled(build_dir) -> bool:
    """Has this directory been compiled? The one predicate every caller should ask."""
    from pathlib import Path as _P

    return (_P(build_dir) / BUILD_SENTINEL).is_file()


# Compile deletes the build dir first, so it only deletes folders that carry this marker (even half-written ones).
BUILD_MARKER = ".coworker-bench-build"


def _clear_build_dir(task_dir: Path, build_dir: Path) -> None:
    """Empty `build_dir` down to the build marker; refuse the task dir or its parents, files, and non-empty folders without the marker."""
    task_abs, build_abs = task_dir.resolve(), build_dir.resolve()
    if task_abs == build_abs or task_abs.is_relative_to(build_abs):
        raise ValueError(
            f"build dir {build_dir} is or contains the task dir {task_dir}; "
            "pick a folder outside the task (the default is <task>/build)"
        )
    if build_dir.exists() or build_dir.is_symlink():
        if not build_dir.is_dir() or build_dir.is_symlink():
            raise ValueError(f"build dir {build_dir} exists and is not a folder; refusing to replace it")
        is_build = (build_dir / BUILD_MARKER).is_file()
        if not is_build and any(build_dir.iterdir()):
            raise ValueError(
                f"build dir {build_dir} is not empty and is not a previous build "
                f"(no {BUILD_MARKER}); refusing to delete it"
            )
        shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True)
    (build_dir / BUILD_MARKER).write_text("")


def compile_task(
    task_dir,
    build_dir=None,
    run_config=None,
    manifest="task.manifest.json",
    *,
    validate_gold=True,
) -> Path:
    task_dir = Path(task_dir)
    build_dir = Path(build_dir) if build_dir else task_dir / "build"
    task = load_manifest(task_dir / manifest)
    if validate_gold and task.goldExecution is not None:
        from coworker_bench.compiler.gold_execution import validate_gold_calls

        validate_gold_calls(task.goldExecution, task, task_dir)
    # precedence: compile default < task-suggested runDefaults < explicit run_config (a run overrides)
    td = task.runDefaults.settings() if task.runDefaults else {}
    rc = {**DEFAULT_RUN, **td, **(run_config or {})}
    if "limits" in td or (run_config and "limits" in run_config):
        rc["limits"] = {**DEFAULT_RUN["limits"], **td.get("limits", {}), **((run_config or {}).get("limits", {}))}
    if "vca" in td or (run_config and "vca" in run_config):
        rc["vca"] = {**DEFAULT_RUN["vca"], **td.get("vca", {}), **((run_config or {}).get("vca", {}))}
    rc["timeModel"] = resolve_time_model(
        td.get("timeModel"),
        (run_config or {}).get("timeModel"),
    )

    _clear_build_dir(task_dir, build_dir)

    copy_assets(task_dir, build_dir)
    # Patches the build copy of the handbook, so it must run after copy_assets.
    from coworker_bench.compiler.authority import inject_authority

    inject_authority(build_dir, task)
    from coworker_bench.compiler.calendar_members import write_calendar_members

    write_calendar_members(task, build_dir)
    write_mail_directory(task, build_dir)
    if rc["deliverables"] == "shown":
        write_deliverables_into_onboarding(task, build_dir)
    _write(build_dir / "mcp_config.json", build_mcp_config(task))
    _write(build_dir / "initial_messages.json", build_initial_messages(task))
    _write(
        build_dir / "agent_config.json",
        {"agent_config_id": rc["harness"], "agent_name": "Target Agent", "agent_config_values": rc["limits"]},
    )
    # Stamped at compile: --grade-only re-scores old snapshots, so grading must not recompute the revision from today's manifest.
    from coworker_bench.task.revision import task_revision

    orchestrator_config = {
        "model": rc["model"],
        "deliverables": rc["deliverables"],
        "revision": task_revision(task_dir).model_dump(),
    }
    orchestrator_config["timeModel"] = rc["timeModel"]
    _write(build_dir / "orchestrator_config.json", orchestrator_config)
    if rc.get("agentExtraArgs"):
        _write(build_dir / "orchestrator_extra_args.json", rc["agentExtraArgs"])
    build_chat_seed(task, build_dir, task_dir)
    build_coordinator_state(
        task,
        build_dir,
        rc["vca"],
        target_harness=rc["harness"],
        time_model=rc.get("timeModel"),
    )
    # Per-actor mount table, read by the fs-rooted servers via ACTOR_FS_TENANCY.
    _write(build_dir / "coordinator_state" / "fs_tenancy.json", build_fs_tenancy(task))
    # Reader-only file; vca_prompts.py returns None when the prompt builder cannot be imported, so it never fails a compile.
    from coworker_bench.compiler.vca_prompts import write_vca_prompts

    # No manifest_sha: it would make builds differ whenever the manifest does, breaking the byte-identical build checks.
    write_vca_prompts(task, build_dir)
    return build_dir


def _main(argv) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Compile a task file into a world folder (build/)")
    ap.add_argument("task_dir")
    ap.add_argument("--build-dir", default=None)
    ap.add_argument("--manifest", default="task.manifest.json")
    args = ap.parse_args(argv)
    out = compile_task(args.task_dir, args.build_dir, manifest=args.manifest)
    print(f"compiled → {out}")
    for p in sorted(out.rglob("*")):
        if p.is_file():
            print("  " + str(p.relative_to(out)))
    return 0
