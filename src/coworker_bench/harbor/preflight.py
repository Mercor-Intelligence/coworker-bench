"""A fast check that the models a Harbor run will call actually answer.

`cb run` calls this before launching Harbor, so a bad key or model name fails in seconds instead of
as a grading failure after the run. The agent and coworker checks call the model through the loop's own
generate_response in a container (the agent image and the world image). The judge check runs the
grader's Claude Code session on the host. Each check first confirms the model's provider key is set.
"""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import tempfile
import tomllib
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from coworker_bench.environment.utils.coworker_model import VCA_EFFORTS, vca_model_override
from coworker_bench.harbor.images import DEFAULT_AGENT_IMAGE
from coworker_bench.provider_env import GATEWAYS_BY_ROLE, missing_key_error, provider_env, role_gateway_set
from coworker_bench.versions import JUDGE_MODEL, VCA_MODEL, VCA_REASONING_EFFORT

DEFAULT_BASE_IMAGE = "coworker-bench-base:local"
LOOP_PYTHON = "/app/runtimes/agent/.venv/bin/python"
DOCKER_TIMEOUT_SEC = 90
JUDGE_TIMEOUT_SEC = 60
_ERROR_MAX = 300

_TEMPLATES = Path(__file__).parent / "templates"

# One user message through the loop's call path. The undecorated function skips @with_retry's backoff
# so a retryable failure surfaces in seconds.
_LOOP_SCRIPT = """\
import asyncio, sys
from coworker_bench.agent.utils.llm import generate_response

def _probe_extra_args() -> dict:
    # argv[1] is the coworkers' reasoning effort (model last); "default" adds nothing
    effort = sys.argv[1].strip().lower() if len(sys.argv) > 2 else ""
    return {"reasoning_effort": effort} if effort and effort != "default" else {}


async def main():
    try:
        await generate_response.__wrapped__(
            model=sys.argv[-1],
            messages=[{"role": "user", "content": "Reply with OK."}],
            tools=[],
            llm_response_timeout=60,
            extra_args=_probe_extra_args(),
        )
    except Exception as e:
        print("ERR", str(e).splitlines()[0])
        return
    print("OK")

asyncio.run(main())
"""


@dataclass(frozen=True)
class ModelCheck:
    role: str
    model: str
    error: str | None
    seconds: float


def check_models(
    agent_model: str | None,
    image: str = DEFAULT_BASE_IMAGE,
    *,
    agent_image: str = DEFAULT_AGENT_IMAGE,
    probe_agent: bool = True,
    package: Path | None = None,
    model_overrides: dict[str, str] | None = None,
) -> list[ModelCheck]:
    """Probe every model a run calls, concurrently: coworkers in `image`, the agent in `agent_image`.

    `agent_model=None` is an oracle run, so only the judge is checked. `probe_agent=False` skips the
    agent, because the probe goes through our loop and says nothing about another agent."""
    packaged = _packaged_models(package) if package is not None else {}
    overrides = model_overrides or {}
    judge_model = overrides.get("CB_JUDGE_MODEL") or _judge_model(packaged.get("judge"))
    vca_effort_check = _vca_effort_check(_packaged_effort(package) if package is not None else None)
    checks = [("judge", judge_model, "host")]
    if agent_model is not None:
        vca_model = overrides.get("CB_VCA_MODEL") or _vca_model(packaged.get("coworkers"))
        checks = [("coworkers", vca_model, "world"), *checks]
        if probe_agent:
            checks = [("agent", agent_model, "agent"), *checks]
    covered = _package_env_checks(package, checks) if package is not None else []
    effort_checks = [_judge_effort_check(judge_model), vca_effort_check]
    # no container is started for a model its container cannot call
    if vca_effort_check.error or any(c.error for c in covered):
        return [*effort_checks, *covered]
    return [
        *effort_checks,
        *asyncio.run(_gather(checks, {"agent": agent_image, "world": image}, vca_effort_check.model)),
    ]


_CONTAINERS = {"agent": "agent", "coworkers": "world", "judge": "verifier"}

_PACKAGED_DEFAULT = r'^\s*{name}\s*[:=]\s*"\$\{{{name}:-([^"}}]*)\}}"'
_PACKAGED_MODEL = r'^\s*CB_PACKAGED_{name}\s*[:=]\s*"([^"]*)"'


def _packaged_models(package: Path) -> dict[str, str]:
    """The coworkers' and the judge's models a package was built for.

    A value set in Harbor's env at run time still wins. A role whose file or line is missing is left out."""
    found = {}
    for role, name, path in (
        ("coworkers", "CB_VCA_MODEL", package / "environment" / "docker-compose.yaml"),
        ("judge", "CB_JUDGE_MODEL", package / "task.toml"),
    ):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if m := re.search(_PACKAGED_MODEL.format(name=name.removeprefix("CB_")), text, re.M) or re.search(
            _PACKAGED_DEFAULT.format(name=name), text, re.M
        ):
            if model := m.group(1).strip():
                found[role] = model
    return found


def _packaged_effort(package: Path) -> str:
    """The coworkers' reasoning effort a package was built for, or "" when the line or the file is missing."""
    try:
        text = (package / "environment" / "docker-compose.yaml").read_text(encoding="utf-8")
    except OSError:
        return ""
    if m := re.search(_PACKAGED_DEFAULT.format(name="CB_VCA_REASONING_EFFORT"), text, re.M):
        return m.group(1).strip()
    return ""


def _declared_env(package: Path) -> dict[str, set[str]]:
    """The variable names a package passes to each container, from its task.toml and docker-compose.yaml."""
    config = tomllib.loads((package / "task.toml").read_text(encoding="utf-8"))
    compose = package / "environment" / "docker-compose.yaml"
    world = (
        compose.read_text(encoding="utf-8").split("environment:", 1)[1].split("healthcheck:", 1)[0]
        if compose.is_file()
        else ""
    )
    return {
        "agent": set(config.get("environment", {}).get("env", {})),
        "world": set(re.findall(r"^\s+([A-Z][A-Z_0-9]*):", world, re.M)),
        "verifier": set(config.get("verifier", {}).get("environment", {}).get("env", {})),
    }


def _package_env_checks(package: Path, checks: list[tuple[str, str, str]]) -> list[ModelCheck]:
    """Report a model whose provider variables the package does not pass to its container.

    The world and verifier declare every known provider's variables, so this catches a provider
    `PROVIDER_ENV` does not list yet."""
    try:
        declared = _declared_env(package)
    except (OSError, tomllib.TOMLDecodeError, IndexError):
        return []
    found = []
    for role, model, _ in checks:
        container = _CONTAINERS[role]
        if role == "agent":
            continue  # ReferenceAgent passes the agent's keys at run time
        if role_gateway_set(role):
            continue  # the gateway holds the keys
        try:
            missing = [n for n in provider_env(model) if n not in declared[container]]
        except ValueError as e:
            found.append(ModelCheck(role, model, str(e), 0.0))
            continue
        if missing:
            found.append(
                ModelCheck(
                    role,
                    model,
                    (
                        f"this package does not pass {', '.join(missing)} to the {container} container, so {model} "
                        f"would start with no key; package again with that model "
                        f"({_REPACKAGE[role]} cb package ...)"
                    ),
                    0.0,
                )
            )
    return found


_REPACKAGE = {
    "agent": "set runDefaults.model in the task, then",
    "coworkers": "CB_VCA_MODEL=<model>",
    "judge": "CB_JUDGE_MODEL=<model>",
}


def _judge_effort_check(judge_model: str) -> ModelCheck:
    """Check the judge's reasoning effort without a call; a bad value would otherwise fail after the run."""
    from coworker_bench.grader.claude_code import judge_call_args, judge_effort

    try:
        judge_call_args(judge_model)
    except ValueError as e:
        return ModelCheck("judge-effort", judge_effort(), str(e), 0.0)
    return ModelCheck("judge-effort", judge_effort() or "(default)", None, 0.0)


def _vca_effort(packaged: str | None = None) -> str:
    """CB_VCA_REASONING_EFFORT, else the package's effort, else the versions.py default.

    "default" sends no `reasoning_effort`, so the provider's own applies."""
    env = os.environ.get("CB_VCA_REASONING_EFFORT", "").strip().lower()
    if env:
        return env
    return packaged or VCA_REASONING_EFFORT


def _vca_effort_check(packaged: str | None = None) -> ModelCheck:
    """Check the coworkers' reasoning effort without a call; a bad value would otherwise fail at world boot."""
    try:
        effort = _vca_effort(packaged)
    except ValueError as e:
        return ModelCheck("coworkers-effort", "(invalid)", str(e), 0.0)
    if effort not in VCA_EFFORTS:
        return ModelCheck(
            "coworkers-effort",
            effort,
            f"CB_VCA_REASONING_EFFORT={effort!r} is not one of {', '.join(VCA_EFFORTS)}",
            0.0,
        )
    return ModelCheck("coworkers-effort", effort, None, 0.0)


def _vca_model(packaged: str | None = None) -> str:
    """CB_VCA_MODEL, else the package's model, else the versions.py default."""
    return vca_model_override() or packaged or VCA_MODEL


def _judge_model(packaged: str | None = None) -> str:
    """CB_JUDGE_MODEL, else the package's model, else the versions.py default."""
    from coworker_bench.grader.claude_code import judge_model_override

    return judge_model_override() or packaged or JUDGE_MODEL


def _forwarded_env(model: str) -> list[str]:
    """The env names a package forwards to the container that calls `model`."""
    return sorted({*provider_env(model), *GATEWAYS_BY_ROLE["agent"][0]})


def _short_error(e: BaseException | str) -> str:
    text = str(e).splitlines()[0] if str(e).splitlines() else repr(e)
    # redact anything that looks like a key
    for var in ("KEY", "TOKEN", "SECRET"):
        for name, value in os.environ.items():
            if var in name and len(value) >= 8 and value in text:
                text = text.replace(value, "<redacted>")
    return text[:_ERROR_MAX]


async def _gather(
    checks: list[tuple[str, str, str]], images: dict[str, str], effort: str = "default"
) -> list[ModelCheck]:
    """Run each check; a container check runs in `images[service]`."""
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="preflight") as pool:
        loop = asyncio.get_running_loop()
        tasks = [
            loop.run_in_executor(pool, _judge_call, model)
            if service == "host"
            else loop.run_in_executor(pool, _loop_call, images[service], model, service, effort)
            for _, model, service in checks
        ]
        results = []
        for (role, model, _), task in zip(checks, tasks):
            try:
                error, seconds = await task
            except Exception as e:  # noqa: BLE001 — a probe reports any failure
                error, seconds = _short_error(e), 0.0
            results.append(ModelCheck(role, model, error, seconds))
        return results


def _build_hint(image: str) -> str:
    """The command that builds `image`."""
    if image == DEFAULT_AGENT_IMAGE:
        return "cb image build --target agent"
    if image == DEFAULT_BASE_IMAGE:
        return "cb image build"
    return "cb image build (--target agent for the agent's image), or pull it"


def _loop_call(image: str, model: str, service: str, effort: str = "") -> tuple[str | None, float]:
    """One `docker run` probe in `image`; env passes by name only, never as a value."""
    t0 = monotonic()
    # the container gets the key by name from this process, so a missing key is known before docker starts
    if problem := missing_key_error(model, *GATEWAYS_BY_ROLE["agent"]):
        return problem, monotonic() - t0
    try:
        subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=10, check=True)
    except FileNotFoundError:
        return "docker not found; install it", monotonic() - t0
    except subprocess.CalledProcessError:
        if "@sha256:" not in image:
            return f"image {image} not found; run {_build_hint(image)}", monotonic() - t0
        try:
            pull = subprocess.run(["docker", "pull", image], capture_output=True, text=True, timeout=300, check=False)
        except subprocess.TimeoutExpired:
            return f"timed out pulling {image}", monotonic() - t0
        if pull.returncode:
            return f"could not pull {image}: {_short_error(pull.stderr)}", monotonic() - t0
    except subprocess.TimeoutExpired:
        return "docker did not answer in 10s", monotonic() - t0
    name = f"cb-preflight-{uuid.uuid4().hex[:12]}"
    argv = (
        ["docker", "run", "--rm", "--name", name]
        + [arg for env_name in _forwarded_env(model) for arg in ("-e", env_name)]
        + [image, LOOP_PYTHON, "-c", _LOOP_SCRIPT, *([effort] if service == "world" else []), model]
    )
    try:
        out = subprocess.run(argv, capture_output=True, text=True, timeout=DOCKER_TIMEOUT_SEC, check=False)
    except subprocess.TimeoutExpired:
        try:  # --rm only reaps a container that exits
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        return f"timed out after {DOCKER_TIMEOUT_SEC}s", monotonic() - t0
    seconds = monotonic() - t0
    last = (out.stdout.strip().splitlines() or [""])[-1]
    if last == "OK":
        return None, seconds
    return _short_error(last.removeprefix("ERR ").strip() or out.stderr), seconds


def _judge_call(model: str) -> tuple[str | None, float]:
    t0 = monotonic()
    from coworker_bench.grader.claude_code import AgentUnavailable, run_agent

    with tempfile.TemporaryDirectory(prefix="coworker-bench-preflight-") as tmp:
        try:
            result = run_agent(
                'Reply with {"ok": true}.',
                model=model,
                cwd=Path(tmp),
                allowed_tools=(),
                timeout=JUDGE_TIMEOUT_SEC,
                output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
            )
        except (AgentUnavailable, ValueError) as e:
            return _short_error(e), monotonic() - t0
        except Exception as e:  # noqa: BLE001 — a probe reports any failure
            return _short_error(e), monotonic() - t0
    seconds = monotonic() - t0
    if result.error is not None:
        if "timed out" in result.error:
            return f"judge did not answer in {JUDGE_TIMEOUT_SEC}s (bad key or model?)", seconds
        return _short_error(result.error), seconds
    if result.output is None:
        return "the session ended without schema-valid output", seconds
    return None, seconds
