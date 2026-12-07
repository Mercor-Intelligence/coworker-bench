"""The Harbor package is laid out for a reader and still boots and grades exactly as the compiled task does."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tomllib
from fnmatch import fnmatch
from pathlib import Path

import pytest
import yaml

from coworker_bench.compiler import compile_task
from coworker_bench.grader.grade import load_checks
from coworker_bench.grader.inputs import CHECKS_FILE_OMITS
from coworker_bench.grader.judge import INSTRUCTIONS_PATH
from coworker_bench.harbor.package import (
    BUILD_EXCLUDES,
    JUDGE_INSTRUCTIONS_IMAGE_PATH,
    MANIFEST_NAME,
    WORLD_IMAGE_DIR,
    PackageError,
    main,
    render_package,
)
from coworker_bench.harbor.readme import scenario_readme
from coworker_bench.task.model import Task

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "first-task"

TREE = [
    "README.md",
    "environment/Dockerfile",
    "environment/docker-compose.yaml",
    "environment/world.Dockerfile",
    "environment/world/access.json",
    "environment/world/apps.json",
    "environment/world/coworkers.json",
    "environment/world/coworkers.oracle.json",
    "environment/world/seed/calendar/calendar.ics",
    "environment/world/seed/calendar/members.json",
    "environment/world/seed/chat/Groups/dm_priya/group_info.json",
    "environment/world/seed/chat/Groups/dm_priya/messages.json",
    "environment/world/seed/chat/Groups/press_floor/group_info.json",
    "environment/world/seed/chat/Groups/press_floor/messages.json",
    "environment/world/seed/chat/identities.json",
    "environment/world/seed/files/jobs/copperleaf-spring-catalog.md",
    "environment/world/seed/files/jobs/job-status.csv",
    "environment/world/seed/files/ops/paper-stock.md",
    "environment/world/seed/files/press/press-schedule.md",
    "environment/world/seed/files/seat/START-HERE.md",
    "environment/world/seed/files/seat/handbook.md",
    "environment/world/seed/mail/directory.json",
    "environment/world/seed/mail/identities.json",
    "environment/world/seed/mail/inbox.mbox",
    "instruction.md",
    "solution/script.json",
    "solution/solve.sh",
    "task.manifest.json",
    "task.toml",
    "tests/Dockerfile",
    "tests/checks.json",
    "tests/judge_instructions.md",
    "tests/seed/files/jobs/copperleaf-spring-catalog.md",
    "tests/seed/files/jobs/job-status.csv",
    "tests/seed/files/ops/paper-stock.md",
    "tests/seed/files/press/press-schedule.md",
    "tests/seed/files/seat/START-HERE.md",
    "tests/seed/files/seat/handbook.md",
    "tests/test.sh",
]

# Files that belong to the agent under test or to the compiler's own bookkeeping, never to the world.
AGENT_ONLY = {
    "initial_messages.json",
    "agent_config.json",
    "orchestrator_config.json",
    "orchestrator_extra_args.json",
    "vca_prompts.json",
    "script.json",
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    root = tmp_path_factory.mktemp("layout")
    task = root / "first-task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    compile_task(task, validate_gold=False)
    out = render_package(task, root / "pk", snapshot="pinned").out_dir
    return task, out


def tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_shipped_packages_match_a_fresh_release_build(tmp_path, monkeypatch):
    for name in ("CB_VCA_MODEL", "CB_JUDGE_MODEL", "CB_VCA_REASONING_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    tasks = [
        shutil.copytree(path.parent, tmp_path / "tasks" / path.parent.name, ignore=shutil.ignore_patterns("build"))
        for path in sorted((REPO / "tasks").glob("*/task.manifest.json"))
    ]
    out = tmp_path / "packages"
    assert main([*map(str, tasks), "--out", str(out), "--compile", "--timeout", "7200", "--snapshot", "v1.0.0"]) == 0
    shipped, fresh = files(REPO / "packages"), files(out)
    stale = sorted(path for path in shipped.keys() | fresh.keys() if shipped.get(path) != fresh.get(path))
    assert not stale, "Regenerate the shipped packages:\n" + "\n".join(stale)


def copy_lines(dockerfile: Path) -> list[tuple[str, str]]:
    return [
        tuple(json.loads(line[len("COPY ") :]))
        for line in dockerfile.read_text().splitlines()
        if line.startswith("COPY ")
    ]


def apply_copies(env: Path) -> dict[str, bytes]:
    """The files under /app/world once world.Dockerfile's COPY lines have run, by path under it. `COPY a/ b/`
    puts a's contents in b; `COPY a b` puts the file a at b.
    """
    image: dict[str, bytes] = {}
    for src, dest in copy_lines(env / "world.Dockerfile"):
        assert dest.startswith(WORLD_IMAGE_DIR + "/"), dest
        rel = dest[len(WORLD_IMAGE_DIR) + 1 :]
        source = env / src.rstrip("/")
        if src.endswith("/"):
            assert source.is_dir() and rel.endswith("/"), src
            image.update({f"{rel}{name}": data for name, data in files(source).items()})
        else:
            assert source.is_file() and not rel.endswith("/"), src
            image[rel] = source.read_bytes()
    return image


def test_the_package_is_exactly_this_tree(built):
    _, out = built
    assert tree(out) == sorted(TREE)


def test_no_file_of_the_agent_sits_in_the_world_folder(built):
    _, out = built
    world = out / "environment" / "world"
    assert not {p.name for p in world.rglob("*")} & AGENT_ONLY
    assert not (world / "gold").exists()
    # nothing of the agent's in the world image's build context or its COPY lines either
    assert not {p.name for p in out.rglob("orchestrator_config.json")}
    assert "initial_messages" not in (out / "environment" / "world.Dockerfile").read_text()


def test_the_world_image_holds_what_the_compiled_build_holds(built):
    """Apply the COPY lines to the package: /app/world is the build, byte for byte, less the files
    BUILD_EXCLUDES names, plus the oracle's config at gold/coordinator_config.json.
    """
    task, out = built
    build = task / "build"
    expected = {
        rel: data
        for rel, data in files(build).items()
        if not any(fnmatch(part, pattern) for part in rel.split("/") for pattern in BUILD_EXCLUDES)
    }
    expected["gold/coordinator_config.json"] = (out / "environment/world/coworkers.oracle.json").read_bytes()
    image = apply_copies(out / "environment")
    assert sorted(image) == sorted(expected)
    assert image == expected
    # the files the boot reads are all there, at the paths it reads
    for path in (
        "mcp_config.json",
        "coordinator_state/config/config.json",
        "coordinator_state/fs_tenancy.json",
        "seed_filesystem/seat/handbook.md",
        "seed_appsdata/mail/inbox.mbox",
        "seed_appsdata/calendar/calendar.ics",
        "chat_seed/identities.json",
        "gold/coordinator_config.json",
    ):
        assert path in image, path
    assert "orchestrator_config.json" not in image


def test_every_file_of_the_world_folder_is_copied_somewhere(built):
    _, out = built
    env = out / "environment"
    covered = set()
    for src, _ in copy_lines(env / "world.Dockerfile"):
        source = env / src.rstrip("/")
        covered |= (
            {p.relative_to(env).as_posix() for p in source.rglob("*") if p.is_file()}
            if source.is_dir()
            else {source.relative_to(env).as_posix()}
        )
    assert covered == {f"world/{p}" for p in tree(env / "world")}


def test_the_seed_drive_is_the_same_in_the_world_and_the_verifier(built):
    _, out = built
    assert files(out / "tests" / "seed" / "files") == files(out / "environment" / "world" / "seed" / "files")


def test_the_checks_file_grades_the_same_checks_without_the_gold_runs(built):
    task, out = built
    manifest = json.loads((task / "task.manifest.json").read_text())
    checks_file = json.loads((out / "tests" / "checks.json").read_text())
    assert set(CHECKS_FILE_OMITS) == {"goldExecution", "runDefaults"}
    assert not set(checks_file) & set(CHECKS_FILE_OMITS)
    assert checks_file["goldPath"] == []
    assert set(checks_file) == set(manifest) - set(CHECKS_FILE_OMITS)
    Task.model_validate(checks_file)
    assert [c.model_dump() for c in load_checks(checks_file)] == [c.model_dump() for c in load_checks(manifest)]
    # the one top-level field the grader still reads besides the checks and the world
    assert checks_file["scenario"] == manifest["scenario"]


def test_the_verifier_carries_the_judges_brief(built):
    _, out = built
    assert (out / "tests" / "judge_instructions.md").read_bytes() == INSTRUCTIONS_PATH.read_bytes()
    assert f"judge_instructions.md {JUDGE_INSTRUCTIONS_IMAGE_PATH}" in (out / "tests" / "Dockerfile").read_text()


def test_test_sh_reads_the_names_the_package_uses(built):
    _, out = built
    script = (out / "tests" / "test.sh").read_text()
    for name in ("checks.json", "seed/files"):
        assert name in script
    assert "grading_contract" not in script and "seed_filesystem" not in script


def test_task_toml_lists_each_keyword_once(built):
    _, out = built
    keywords = tomllib.loads((out / "task.toml").read_text())["task"]["keywords"]
    assert keywords == ["coworker-bench", "living-world", "mcp"]
    assert len(keywords) == len(set(keywords))


def test_the_package_carries_no_agent(built):
    _, out = built
    assert not (out / "agent").exists()


def test_the_readme_is_the_scenario_with_names(built):
    task, out = built
    manifest = json.loads((task / MANIFEST_NAME).read_text())
    readme = (out / "README.md").read_text()
    assert readme == scenario_readme(manifest)
    assert readme.startswith(f"# {manifest['title']}\n")
    assert not re.search(r"<[a-z0-9_]+>", readme), "an actor id was not replaced by a name"
    assert manifest["targetAgent"]["name"] in readme


def test_a_build_file_the_package_does_not_place_is_refused(built, tmp_path):
    task, _ = built
    stray = tmp_path / "first-task"
    shutil.copytree(task, stray)
    (stray / "build" / "notes.txt").write_text("an unplaced file")
    with pytest.raises(PackageError, match=r"notes.txt"):
        render_package(stray, tmp_path / "pk", snapshot="pinned")


def test_an_app_seed_name_that_could_break_a_copy_line_is_refused(built, tmp_path):
    """A seed folder name goes into a world.Dockerfile COPY instruction, so a newline there could add a RUN
    step at build time.
    """
    task, _ = built
    bad = tmp_path / "first-task"
    shutil.copytree(task, bad)
    (bad / "build" / "seed_appsdata" / "mail\nRUN touch /pwned").mkdir(parents=True)
    with pytest.raises(PackageError, match="app seed folder names"):
        render_package(bad, tmp_path / "pk", snapshot="pinned")


def test_world_copy_lines_use_the_json_form(built):
    _, pkg = built
    lines = [
        line for line in (pkg / "environment" / "world.Dockerfile").read_text().splitlines() if line.startswith("COPY ")
    ]
    assert lines and all(line.startswith('COPY ["world/') for line in lines)


def test_solve_sh_plays_the_script_with_the_prompt_and_config_it_holds(built, tmp_path):
    """The oracle's path: solve.sh reads script.json and hands the harness the same opening messages, loop
    config and script the compiled task holds. A stand-in `uv` records what it got.
    """
    task, out = built
    script = json.loads((out / "solution" / "script.json").read_text())
    build = task / "build"
    assert script["initialMessages"] == json.loads((build / "initial_messages.json").read_text())
    expected_config = json.loads((build / "agent_config.json").read_text())

    logs, run = tmp_path / "logs", tmp_path / "run"
    (tmp_path / "bin").mkdir()
    run.mkdir()
    seen = tmp_path / "seen.json"
    uv = tmp_path / "bin" / "uv"
    uv.write_text(
        "#!/usr/bin/env python3\nimport json, sys\n"
        "a = sys.argv\n"
        "get = lambda flag: a[a.index(flag) + 1]\n"
        f"json.dump({{'argv': a, 'messages': json.load(open(get('--initial-messages'))),"
        f" 'config': json.load(open(get('--agent-config')))}}, open({str(seen)!r}, 'w'))\n"
    )
    uv.chmod(0o755)
    text = (
        (out / "solution" / "solve.sh")
        .read_text()
        .replace("/logs/agent", str(logs))
        .replace("cd /app/runtimes/agent", f"cd {shlex.quote(str(run))}")
    )
    (out / "solution" / "solve.run.sh").write_text(text)
    env = {**os.environ, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
    try:
        proc = subprocess.run(
            ["bash", str(out / "solution" / "solve.run.sh")], env=env, capture_output=True, text=True, check=False
        )
    finally:
        (out / "solution" / "solve.run.sh").unlink()
    assert proc.returncode == 0, proc.stderr
    got = json.loads(seen.read_text())
    assert got["messages"] == json.loads((build / "initial_messages.json").read_text())
    assert got["config"]["agent_config_id"] == "scripted_agent"
    assert got["config"]["agent_config_values"]["script"] == script["target"]
    assert {k: v for k, v in got["config"]["agent_config_values"].items() if k != "script"} == expected_config[
        "agent_config_values"
    ]
    assert got["argv"][got["argv"].index("--orchestrator-model") + 1] == "scripted_agent"


def first_from(dockerfile: Path) -> str:
    return next(line.split()[1] for line in dockerfile.read_text().splitlines() if line.startswith("FROM "))


def test_each_container_builds_on_its_own_image(built):
    _, out = built
    assert first_from(out / "tests" / "Dockerfile") == "coworker-bench-grader:local"
    assert first_from(out / "environment" / "Dockerfile") == "coworker-bench-agent:local"
    assert first_from(out / "environment" / "world.Dockerfile") == "coworker-bench-base:local"


def test_the_grader_image_has_the_file_the_verifier_replaces(built, tmp_path):
    from coworker_bench.harbor.images import stage_grader_context

    ctx = stage_grader_context(Path(__file__).resolve().parents[1], tmp_path / "ctx")
    assert (
        JUDGE_INSTRUCTIONS_IMAGE_PATH.removeprefix("/app/")
        == (ctx / "ctx" / "core" / JUDGE_INSTRUCTIONS_IMAGE_PATH.removeprefix("/app/"))
        .relative_to(ctx / "ctx" / "core")
        .as_posix()
    )
    assert (ctx / "ctx" / "core" / JUDGE_INSTRUCTIONS_IMAGE_PATH.removeprefix("/app/")).is_file()


def test_the_package_names_the_images_it_was_given(tmp_path):
    root = tmp_path
    task = root / "first-task"
    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    compile_task(task, validate_gold=False)
    out = render_package(
        task, root / "pk", base_image="reg.example/b:1", agent_image="reg.example/a:1", grader_image="reg.example/g:1"
    ).out_dir
    assert first_from(out / "tests" / "Dockerfile") == "reg.example/g:1"
    assert first_from(out / "environment" / "Dockerfile") == "reg.example/a:1"
    assert first_from(out / "environment" / "world.Dockerfile") == "reg.example/b:1"
    with pytest.raises(Exception, match="grader_image"):
        render_package(task, root / "pk2", grader_image="bad image")
    with pytest.raises(Exception, match="agent_image"):
        render_package(task, root / "pk3", agent_image="bad image")


def test_the_world_build_context_is_a_literal_path(built):
    # A runner can resolve the build path from the context without interpolating variables.
    _, out = built
    compose = yaml.safe_load((out / "environment" / "docker-compose.yaml").read_text())
    build = compose["services"]["world"]["build"]
    assert build["context"] == "." and "$" not in build["dockerfile"]


def test_the_packaged_world_carries_the_coworker_effort(built):
    _, out = built
    text = (out / "environment" / "docker-compose.yaml").read_text()
    assert 'CB_VCA_REASONING_EFFORT: "${CB_VCA_REASONING_EFFORT:-none}"' in text


def test_the_packaged_effort_is_the_compiled_one(tmp_path):
    task = tmp_path / "first-task"
    import shutil

    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    compile_task(task, run_config={"vca": {"extraArgs": {"reasoning_effort": "low"}}}, validate_gold=False)
    out = render_package(task, tmp_path / "pk", snapshot="pinned").out_dir
    text = (out / "environment" / "docker-compose.yaml").read_text()
    assert 'CB_VCA_REASONING_EFFORT: "${CB_VCA_REASONING_EFFORT:-low}"' in text


def test_an_env_effort_beats_the_compiled_one(tmp_path, monkeypatch):
    task = tmp_path / "first-task"
    import shutil

    shutil.copytree(EXAMPLE, task, ignore=shutil.ignore_patterns("build"))
    compile_task(task, run_config={"vca": {"extraArgs": {"reasoning_effort": "low"}}}, validate_gold=False)
    monkeypatch.setenv("CB_VCA_REASONING_EFFORT", "minimal")
    out = render_package(task, tmp_path / "pk", snapshot="pinned").out_dir
    text = (out / "environment" / "docker-compose.yaml").read_text()
    assert 'CB_VCA_REASONING_EFFORT: "${CB_VCA_REASONING_EFFORT:-minimal}"' in text


def test_the_root_manifest_is_the_task_file_and_reaches_no_container(built):
    task, out = built
    root_manifest = json.loads((out / MANIFEST_NAME).read_text())
    assert root_manifest == Task.model_validate_json((task / MANIFEST_NAME).read_text()).model_dump(
        mode="json", by_alias=True, exclude_none=True
    )
    for context in ("environment", "tests", "solution"):
        assert not (out / context / MANIFEST_NAME).exists()
    assert MANIFEST_NAME not in apply_copies(out / "environment")
