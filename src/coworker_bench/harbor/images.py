"""Stage and build the Harbor images.

Three images, one per container of a packaged task:

- the base (docker/harbor-base.Dockerfile): the substrate image plus the world's entrypoint.
- the agent's (docker/harbor-agent.Dockerfile): a bare OS with the agent loop and its locked
  libraries. Nothing of the world's engine, the grader or the judge is in it.
- the verifier's (docker/harbor-grader.Dockerfile): a bare OS with the grader, the judge and the
  world files the grader imports (GRADER_INCLUDES). The judge can read none of the world's apps,
  gateway or coordinator runtime.

Docker is driven through argv lists, never a shell string.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from coworker_bench.versions import JUDGE_CLAUDE_CODE_VERSION, NODE_SHA256_BY_ARCH, NODE_VERSION

HARBOR_DIR = Path(__file__).resolve().parent
REPO_ROOT = HARBOR_DIR.parents[2]
BASE_DOCKERFILE = REPO_ROOT / "docker" / "harbor-base.Dockerfile"
IMAGE_CONTENTS_FILE = REPO_ROOT / "docker" / "harbor-base.contents.txt"
AGENT_DOCKERFILE = REPO_ROOT / "docker" / "harbor-agent.Dockerfile"
AGENT_CONTENTS_FILE = REPO_ROOT / "docker" / "harbor-agent.contents.txt"
GRADER_DOCKERFILE = REPO_ROOT / "docker" / "harbor-grader.Dockerfile"
GRADER_CONTENTS_FILE = REPO_ROOT / "docker" / "harbor-grader.contents.txt"
JUDGE_TOOLS_REQUIREMENTS = "src/coworker_bench/environment/apps/code/agent-requirements.txt"
CONTAINER_SCRIPTS = ("world_entrypoint.sh", "world_model_probe.py")
BASE_CORE_FILES = ("provider_env.py", "versions.py")
DEFAULT_SUBSTRATE = "coworker-bench-substrate:local"
DEFAULT_AGENT_IMAGE = "coworker-bench-agent:local"
DEFAULT_GRADER_IMAGE = "coworker-bench-grader:local"
# Nothing but a repository path plus a tag reaches a docker argv.
IMAGE_REF_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,200}:[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
# The agent image's allowlist (repo-relative): the agent loop and the lock of its libraries. An agent
# that installs itself in `main` can read every file in the image. Pinned by docker/harbor-agent.contents.txt.
AGENT_INCLUDES = ("src/coworker_bench/agent",)
AGENT_RUNTIME_FILES = ("runtimes/agent/pyproject.toml", "runtimes/agent/uv.lock")
CORE_TREE_IGNORE = (
    "__pycache__",
    "*.pyc",
    ".DS_Store",
    ".venv",
    ".basedpyright",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".env",
    ".env.*",
)


# The verifier image's allowlist (repo-relative). The judge reads any file in its container, so the
# image holds only what grading imports. A directory entry is copied whole minus CORE_TREE_IGNORE and
# READMEs. Pinned by docker/harbor-grader.contents.txt; tests/test_harbor_grader_image.py checks it
# covers the grader's whole import closure.
GRADER_INCLUDES = (
    "pyproject.toml",
    "uv.lock",
    "src/coworker_bench/versions.py",
    "src/coworker_bench/provider_env.py",
    "src/coworker_bench/task",
    "src/coworker_bench/grader",
    *(
        f"src/coworker_bench/compiler/{m}.py"
        for m in (
            "__init__",
            "apps",
            "assets",
            "chat",
            "chat_seed",
            "coordinator",
            "deliverables",
            "fs_tenancy",
            "mail_directory",
            "mail_seed",
            "prompt",
            "seat",
        )
    ),
    *(
        f"src/coworker_bench/environment/coordinator/{m}"
        for m in (
            "deliveries.py",
            "lifecycle.py",
            "mail_recipients.py",
            "tool_audience.py",
            "checkpoints/check_occurrences.py",
            "agents/models.py",
            "checkpoints/models.py",
            "config/models.py",
            "events/models.py",
        )
    ),
    "src/coworker_bench/environment/utils/tool_names.py",
    *(
        f"src/coworker_bench/environment/apps/_shared/world_contract/world_contract/{m}.py"
        for m in ("__init__", "envelope", "mailfmt")
    ),
)
GRADER_CONTAINER_SCRIPTS = ("grade_to_reward.py",)


_DOCKERIGNORE = (
    ".DS_Store\n**/.DS_Store\n**/.basedpyright\n**/.mypy_cache\n"
    "**/.pytest_cache\n**/.ruff_cache\n**/__pycache__\n**/*.pyc\n"
    "**/.venv\n**/node_modules\n"
)


class ImageError(ValueError):
    pass


def validate_image_ref(ref: str) -> str:
    if not IMAGE_REF_RE.match(ref):
        raise ImageError(f"not an image reference with a tag: {ref!r}")
    return ref


def stage_base_context(repo: Path, ctx: Path) -> Path:
    """Copy the world's entrypoint and model routing into `ctx/`."""
    ctx = Path(ctx).resolve()
    if ctx.exists():
        shutil.rmtree(ctx)
    (ctx / "ctx" / "container").mkdir(parents=True)
    for name in CONTAINER_SCRIPTS:
        shutil.copy(HARBOR_DIR / "container" / name, ctx / "ctx" / "container" / name)
    (ctx / "ctx" / "core").mkdir()
    for name in BASE_CORE_FILES:
        shutil.copy(repo / "src" / "coworker_bench" / name, ctx / "ctx" / "core" / name)
    (ctx / "Dockerfile").write_text(_render_dockerfile(BASE_DOCKERFILE), encoding="utf-8")
    (ctx / ".dockerignore").write_text(_DOCKERIGNORE, encoding="utf-8")
    return ctx


def stage_agent_context(repo: Path, ctx: Path) -> Path:
    """Copy the agent loop and its lock into `ctx/`."""
    repo = Path(repo).resolve()
    ctx = Path(ctx).resolve()
    if ctx.exists():
        shutil.rmtree(ctx)
    for rel in AGENT_INCLUDES:
        shutil.copytree(
            repo / rel,
            ctx / "ctx" / "agent",
            symlinks=True,
            ignore=shutil.ignore_patterns(*CORE_TREE_IGNORE, "README.md"),
        )
    (ctx / "ctx" / "runtime").mkdir(parents=True)
    for rel in AGENT_RUNTIME_FILES:
        shutil.copy(repo / rel, ctx / "ctx" / "runtime" / Path(rel).name)
    (ctx / "Dockerfile").write_text(_render_dockerfile(AGENT_DOCKERFILE), encoding="utf-8")
    (ctx / ".dockerignore").write_text(_DOCKERIGNORE, encoding="utf-8")
    return ctx


def stage_grader_context(repo: Path, ctx: Path) -> Path:
    """Copy the allowlisted core files, the judge's tool libraries and the grading script into `ctx/`."""
    repo = Path(repo).resolve()
    ctx = Path(ctx).resolve()
    if ctx.exists():
        shutil.rmtree(ctx)
    for rel in GRADER_INCLUDES:
        src = repo / rel
        dest = ctx / "ctx" / "core" / rel
        if src.is_dir():
            shutil.copytree(src, dest, symlinks=True, ignore=shutil.ignore_patterns(*CORE_TREE_IGNORE, "README.md"))
        elif src.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(src, dest)
        else:
            raise ImageError(f"the grader image lists {rel}, which does not exist")
    (ctx / "ctx" / "container").mkdir(parents=True)
    for name in GRADER_CONTAINER_SCRIPTS:
        shutil.copy(HARBOR_DIR / "container" / name, ctx / "ctx" / "container" / name)
    (ctx / "ctx" / "judge-tools").mkdir(parents=True)
    shutil.copy(repo / JUDGE_TOOLS_REQUIREMENTS, ctx / "ctx" / "judge-tools" / "requirements.txt")
    (ctx / "Dockerfile").write_text(_render_dockerfile(GRADER_DOCKERFILE), encoding="utf-8")
    (ctx / ".dockerignore").write_text(_DOCKERIGNORE, encoding="utf-8")
    return ctx


def _render_dockerfile(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    values = {
        "@NODE_VERSION@": NODE_VERSION,
        "@NODE_SHA256_AMD64@": NODE_SHA256_BY_ARCH["amd64"],
        "@NODE_SHA256_ARM64@": NODE_SHA256_BY_ARCH["arm64"],
    }
    # A Dockerfile that installs Node names each placeholder once; the others name none.
    uses_node = "@NODE_VERSION@" in text
    for placeholder, value in values.items():
        if text.count(placeholder) != (1 if uses_node else 0):
            raise ImageError(f"unexpected Node build placeholder in {path}: {placeholder}")
        text = text.replace(placeholder, value)
    return text


def context_manifest(ctx: Path) -> list[str]:
    """Every file under the staged context, as sorted context-relative paths (the Dockerfile excluded)."""
    ctx = Path(ctx).resolve()
    return sorted(
        p.relative_to(ctx).as_posix()
        for p in ctx.rglob("*")
        if p.is_file() and p.relative_to(ctx).as_posix() not in ("Dockerfile", ".dockerignore")
    )


def build_argv(
    ctx: Path,
    tag: str,
    *,
    substrate: str | None = DEFAULT_SUBSTRATE,
    platform: str | None = None,
    judge: bool = True,
) -> list[str]:
    """`substrate` is None for the images that start from a bare OS; `judge` is for the grader image only."""
    validate_image_ref(tag)
    argv = ["docker", "build", "-f", str(Path(ctx) / "Dockerfile")]
    if substrate is not None:
        argv += ["--build-arg", f"BASE_IMAGE={validate_image_ref(substrate)}"]
    if judge:
        argv += ["--build-arg", f"JUDGE_CLAUDE_CODE_VERSION={JUDGE_CLAUDE_CODE_VERSION}"]
    argv += ["-t", tag]
    if platform:
        if not re.match(r"^linux/(amd64|arm64)$", platform):
            raise ImageError(f"platform must be linux/amd64 or linux/arm64: {platform!r}")
        argv += ["--platform", platform]
    argv.append(str(ctx))
    return argv


def build_base(ctx: Path, tag: str, **kw) -> int:
    """Run a build with BuildKit, passing docker only the environment it needs."""
    env = {
        "DOCKER_BUILDKIT": "1",
        **{k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "DOCKER_HOST", "DOCKER_CONFIG")},
    }
    return subprocess.run(build_argv(ctx, tag, **kw), env=env).returncode


def push_image(tag: str) -> int:
    return subprocess.run(["docker", "push", validate_image_ref(tag)]).returncode
