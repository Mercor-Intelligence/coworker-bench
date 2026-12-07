"""Run Claude Code headless and return what it produced; both judges run through `run_agent`.

Input: a prompt, a model, the allowed tools, text to append to the system prompt, and the JSON schema
the final output must meet. Output: an `AgentResult` with the schema-valid output or an error, the cost
and the token usage. `AgentUnavailable` means Claude Code cannot start here.

A judge reads no settings, memory or skills from any folder (`setting_sources=[]`, an empty config
folder per session, `set_aside` for the run's own CLAUDE.md-style files), and sees only the gateway's
environment keys (`AGENT_ENV`). Text the graded agent wrote therefore cannot reach a judge as
settings. The scrub covers the judge's own process: the process that starts it keeps its credentials,
and a judge that runs Bash as the same user can read them through /proc.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import os
import random
import re
import shutil
import sys
import tempfile
from collections.abc import AsyncGenerator, Callable, Coroutine, Mapping, Sequence
from contextlib import ExitStack, aclosing
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from coworker_bench.provider_env import GATEWAYS_BY_ROLE, missing_key_error, resolve_role_model
from coworker_bench.versions import JUDGE_MODEL

# Background work would outlive the session, so it is off; the Bash cap is raised so long foreground work finishes.
HEADLESS_ENV = {
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "BASH_DEFAULT_TIMEOUT_MS": str(60 * 60 * 1000),
    "BASH_MAX_TIMEOUT_MS": str(60 * 60 * 1000),
}

# The only inherited environment names a session keeps; `agent_env` empties the rest.
AGENT_ENV = frozenset(
    {
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "PATH",
        "HOME",
        "TMPDIR",
        "SHELL",
        "LANG",
        "LC_ALL",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "CLAUDE_CONFIG_DIR",
    }
)

# USD per token (input, output, cache read), from LiteLLM's model_cost; other models use LiteLLM's table.
GATEWAY_PRICES = {
    "fireworks_ai/accounts/fireworks/models/deepseek-v4p1-flash": (3e-07, 1.2e-06, 6e-09),
    "openai/gpt-5.6-terra": (2e-06, 1.2e-05, 2e-07),
}
# Seconds before re-running a session the provider refused transiently.
RETRY_BACKOFF = (30, 60, 120, 240)
TRANSIENT_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
# Fireworks reports an engine outage as a 400.
TRANSIENT_400 = ("BackendEngineShutdown", "temporarily unavailable")
# The tool inputs that name what was read or run; never `content`, `old_string` or `new_string`.
TOOL_TRACE_KEYS = ("file_path", "path", "pattern", "glob", "command")
TOOL_TRACE_CHARS = 500


CLAUDE_PROVIDER = "anthropic/"


def is_routed(model: str) -> bool:
    """True for a model named with a LiteLLM provider prefix (`fireworks_ai/...`, `openai/...`), which
    Claude Code reaches through the gateway under that name. A Claude model is named bare."""
    return "/" in model and not model.startswith(CLAUDE_PROVIDER)


_MODEL_ENV = "CB_JUDGE_MODEL"
_EFFORT_ENV = "CB_JUDGE_REASONING_EFFORT"
_JUDGE_TIMEOUT_ENV = "CB_JUDGE_TIMEOUT_SEC"
DEFAULT_TIMEOUT = 60 * 20

# No Edit: the evidence is read-only. Write is for scratch code only.
JUDGE_TOOLS = ("Read", "Grep", "Glob", "Bash", "Write")


def judge_timeout_sec() -> int:
    """The judge's time limit in seconds: CB_JUDGE_TIMEOUT_SEC, else 20 minutes."""
    value = os.environ.get(_JUDGE_TIMEOUT_ENV)
    if value is None:
        return DEFAULT_TIMEOUT
    try:
        timeout = int(value)
    except ValueError:
        raise ValueError(f"{_JUDGE_TIMEOUT_ENV} must be a positive integer") from None
    if timeout <= 0:
        raise ValueError(f"{_JUDGE_TIMEOUT_ENV} must be a positive integer")
    return timeout


def judge_model_override() -> str:
    """The judge's model from the package's runtime settings."""
    if "CB_PACKAGED_JUDGE_MODEL" in os.environ:
        model, message = resolve_role_model(_MODEL_ENV, os.environ)
        if message:
            print(message, file=sys.stderr)
        return model
    return (os.environ.get(_MODEL_ENV) or "").strip()


def judge_effort() -> str:
    """The judge's reasoning effort from `CB_JUDGE_REASONING_EFFORT`, or "" when it is unset or blank."""
    return (os.environ.get(_EFFORT_ENV) or "").strip()


def judge_model(requested: str | None = None) -> str:
    """The model id the judge runs; `CB_JUDGE_MODEL` overrides any request, and says so."""
    chosen = (requested or JUDGE_MODEL).removeprefix(CLAUDE_PROVIDER)
    override = judge_model_override()
    if not override or override == chosen:
        return chosen
    print(
        f"[grade] ⚠ JUDGE MODEL OVERRIDDEN: {override!r} (requested {chosen!r}, set via "
        f"{_MODEL_ENV}). Verdicts from an overridden grader are not comparable with recorded runs.",
        file=sys.stderr,
    )
    return override


GATEWAY_EFFORTS = ("low", "medium", "high", "xhigh")
CLAUDE_EFFORTS = (*GATEWAY_EFFORTS, "max")


def judge_call_args(requested: str | None = None) -> dict[str, str]:
    """The judge's options from `CB_JUDGE_REASONING_EFFORT`, keyed as the judge's model takes them;
    unset leaves the provider's default effort. Raises ValueError for a value the judge's model does
    not take, so a typo stops the grade before any judge call."""
    model = judge_model_override() or (requested or JUDGE_MODEL)
    effort = judge_effort()
    if not effort or effort.lower() == "default":
        return {}
    gateway = is_routed(model)
    allowed = GATEWAY_EFFORTS if gateway else CLAUDE_EFFORTS
    if effort not in allowed:
        raise ValueError(
            f"{_EFFORT_ENV}={effort!r} is not one of {', '.join(allowed)} "
            f"(or empty or 'default', for the provider's own) for the judge model {model!r}"
        )
    return {"reasoning_effort" if gateway else "effort": effort}


# Names Claude Code loads as instructions or settings; a run's file with one is written under `name + SET_ASIDE`.
INSTRUCTION_FILES = frozenset({"claude.md", "claude.local.md", "agents.md"})
SETTINGS_DIR = ".claude"
SET_ASIDE = ".from-snapshot"


def set_aside(name: str) -> str:
    """`name` with any CLAUDE.md, CLAUDE.local.md, AGENTS.md file or `.claude` folder renamed by appending `SET_ASIDE`."""
    parts = name.split("/")
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part.lower() == SETTINGS_DIR or (last and part.lower() in INSTRUCTION_FILES):
            parts[i] = part + SET_ASIDE
    return "/".join(parts)


def write_files(files: Mapping[str, bytes], dest: Path) -> Path:
    """Write `files` (name → bytes) under `dest`, emptied first, and return `dest`.

    A name that is absolute or climbs out of `dest` is skipped. Files are read-only because one copy
    serves every judge session and vote."""
    if dest.exists():
        for p in dest.rglob("*"):
            if not p.is_symlink():
                p.chmod(0o755 if p.is_dir() else 0o644)
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, raw in files.items():
        norm = os.path.normpath(name)
        if os.path.isabs(norm) or norm.startswith(".."):
            continue
        p = dest / set_aside(norm)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():  # a name repeated in the archive: the later copy wins
            p.chmod(0o644)
        p.write_bytes(raw)
        written.append(p)
    for p in written:
        p.chmod(0o444)
    return dest


class AgentUnavailable(RuntimeError):
    """Claude Code cannot be started here. Distinct from an agent that ran and failed."""


@dataclass(frozen=True)
class AgentResult:
    output: Any  # the schema-validated result; None on error or with no schema
    cost_usd: float | None  # None when the session reported no cost
    error: str | None = None
    # The failure was the API, the transport or the clock.
    infrastructure: bool = False
    transient: bool = False
    usage: dict[str, int] = field(default_factory=dict)
    turns: int | None = None
    # Tool name plus what it read or ran (`TOOL_TRACE_KEYS`); results are not kept.
    tool_calls: list[dict[str, str]] = field(default_factory=list)


class _CallArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Thinking(_CallArgs):
    type: Literal["adaptive", "enabled", "disabled"]
    budget_tokens: int | None = Field(default=None, ge=1024)


class ClaudeCallArgs(_CallArgs):
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    thinking: Thinking | None = None


class GatewayCallArgs(_CallArgs):
    """`reasoning_effort` becomes Claude Code's effort, which the gateway reads as `output_config.effort`."""

    reasoning_effort: Literal["low", "medium", "high", "xhigh"] | None = None
    thinking: Thinking | None = None


def checked_call_args(model: str, args: Mapping[str, Any] | None) -> dict[str, Any]:
    schema = GatewayCallArgs if is_routed(model) else ClaudeCallArgs
    try:
        return schema.model_validate(args or {}).model_dump(exclude_none=True)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ValueError(f"{model} takes {', '.join(schema.model_fields)}. {problems}") from None


def ensure_available() -> None:
    """Raise `AgentUnavailable` now, before a caller spends minutes preparing work for an agent."""
    try:
        import claude_agent_sdk  # noqa: F401 — the wheel bundles the CLI it drives
    except ImportError as e:
        raise AgentUnavailable("claude-agent-sdk is not installed in this environment") from e


def header_env(name: str, header: str) -> str:
    """Env var holding one MCP server header for the agent process, so its value is never in config or argv."""
    return "CB_MCP_" + re.sub(r"[^A-Z0-9]", "_", f"{name}_{header}".upper())


def env_headers(mcp_servers: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The servers with each HTTP header replaced by a `${VAR}` reference, and the variables' values."""
    servers, env = {}, {}
    for name, server in mcp_servers.items():
        headers = server.get("headers") if isinstance(server, Mapping) else None
        if headers:
            env |= {header_env(name, key): value for key, value in headers.items()}
            server = {**server, "headers": {key: f"${{{header_env(name, key)}}}" for key in headers}}
        servers[name] = server
    return servers, env


def run_agent(
    prompt: str,
    *,
    model: str,
    cwd: Path,
    allowed_tools: Sequence[str],
    timeout: float,
    output_schema: dict | None = None,
    add_dirs: Sequence[Path] = (),
    call_args: Mapping[str, Any] | None = None,
    system_append: str | None = None,
    mcp_servers: Mapping[str, Any] | None = None,
    disallowed_tools: Sequence[str] = (),
) -> AgentResult:
    """Run the agent until it returns `output_schema`-valid output; blocking, and safe inside a running event loop."""
    ensure_available()
    from claude_agent_sdk import ClaudeAgentOptions
    from claude_agent_sdk.types import SystemPromptPreset

    model = model.removeprefix(CLAUDE_PROVIDER)
    routed = is_routed(model)
    priced = model
    call_args = checked_call_args(model, call_args)
    env = dict(HEADLESS_ENV)
    # With no ANTHROPIC_BASE_URL of the caller's own, calls go through the local LiteLLM gateway.
    own_gateway = bool(os.environ.get("ANTHROPIC_BASE_URL", "").strip())
    if not own_gateway and (problem := missing_key_error(model, *GATEWAYS_BY_ROLE["judge"])):
        raise AgentUnavailable(problem)
    if routed:
        env |= _routed_env(model)
        if "reasoning_effort" in call_args:
            call_args["effort"] = call_args.pop("reasoning_effort")

    servers, header_values = env_headers(mcp_servers or {})
    env |= header_values
    system_prompt: SystemPromptPreset = {"type": "preset", "preset": "claude_code"}
    if system_append:
        system_prompt["append"] = system_append
    with ExitStack() as stack:
        if not own_gateway:
            from coworker_bench.grader import gateway

            base_url, key = stack.enter_context(gateway.serve())
            # An inherited ANTHROPIC_AUTH_TOKEN would be sent instead of the gateway's key.
            env |= {"ANTHROPIC_BASE_URL": base_url, "ANTHROPIC_API_KEY": key, "ANTHROPIC_AUTH_TOKEN": ""}
        config = stack.enter_context(tempfile.TemporaryDirectory(prefix="coworker-bench-judge-config-"))
        env["CLAUDE_CONFIG_DIR"] = config
        options = ClaudeAgentOptions(
            model=model,
            cwd=str(cwd),
            allowed_tools=list(allowed_tools),
            permission_mode="acceptEdits",
            system_prompt=system_prompt,
            setting_sources=[],
            add_dirs=[str(d) for d in add_dirs],
            env=agent_env(env),
            output_format={"type": "json_schema", "schema": output_schema} if output_schema else None,
            include_partial_messages=routed,
            mcp_servers=servers,
            disallowed_tools=list(disallowed_tools),
            **call_args,
        )
        result = _blocking(partial(_session, prompt, options, timeout))
    return replace(result, cost_usd=gateway_cost(priced, result.usage)) if routed else result


def agent_env(extra: Mapping[str, str]) -> dict[str, str]:
    """The session's environment: each inherited name outside `AGENT_ENV` emptied, not omitted (the SDK
    lays `ClaudeAgentOptions.env` over `os.environ`), then `extra`."""
    merged = {key: (value if key in AGENT_ENV else "") for key, value in os.environ.items() if value != ""}
    merged |= {key: value for key, value in extra.items() if value != "" or key in merged}
    return merged


def _routed_env(model: str) -> dict[str, str]:
    """Env for a model that is not a Claude model, which the gateway serves under its full name."""
    return {
        # Claude Code's background calls name a Haiku model, which routed models lack.
        "ANTHROPIC_SMALL_FAST_MODEL": model,
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
        "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1",
        "CLAUDE_CODE_MAX_RETRIES": "15",
    }


def gateway_cost(model: str, usage: Mapping[str, int]) -> float | None:
    """Price Claude Code's reported usage of a routed model; None for a model with no known price."""
    fresh = usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
    cached = usage.get("cache_read_input_tokens", 0)
    if model in GATEWAY_PRICES:
        prompt, completion, cache_read = GATEWAY_PRICES[model]
        return prompt * fresh + completion * usage.get("output_tokens", 0) + cache_read * cached
    try:
        import litellm

        prompt_cost, completion_cost = litellm.cost_per_token(
            model=model,
            prompt_tokens=fresh + cached,
            completion_tokens=usage.get("output_tokens", 0),
            cache_read_input_tokens=cached,
        )
    except Exception:  # noqa: BLE001 - a model LiteLLM has no price for
        return None
    return prompt_cost + completion_cost


async def _session(prompt: str, options: Any, timeout: float) -> AgentResult:
    """Run attempts until one is not transient or the next backoff would pass the deadline."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    calls: dict[str, dict[str, int]] = {}
    cost: float | None = None
    turns: int | None = None
    backoffs = iter(RETRY_BACKOFF)
    while True:
        # Only the returned attempt's tool calls are kept.
        uses: dict[str, dict[str, str]] = {}
        result = await _attempt(prompt, options, timeout, deadline, calls, uses)
        if result.cost_usd is not None:
            cost = (cost or 0.0) + result.cost_usd
        if result.turns is not None:
            turns = (turns or 0) + result.turns
        wait = next(backoffs, None)
        if wait is not None:
            wait *= random.uniform(1, 1.25)
        if not result.transient or wait is None or loop.time() + wait >= deadline:
            return replace(result, cost_usd=cost, turns=turns, tool_calls=list(uses.values()))
        await asyncio.sleep(wait)


async def _attempt(
    prompt: str,
    options: Any,
    timeout: float,
    deadline: float,
    calls: dict[str, dict[str, int]],
    uses: dict[str, dict[str, str]],
) -> AgentResult:
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeSDKError,
        CLIConnectionError,
        CLINotFoundError,
        ResultMessage,
        StreamEvent,
        ToolUseBlock,
        query,
    )

    call: dict[str, int] = {}

    def ended(
        output: Any,
        cost: float | None,
        error: str | None = None,
        *,
        turns: int | None = None,
        infrastructure: bool = False,
        transient: bool = False,
    ) -> AgentResult:
        usage: dict[str, int] = {}
        for call in calls.values():
            for key, value in call.items():
                usage[key] = usage.get(key, 0) + value
        return AgentResult(
            output, cost, error, infrastructure=infrastructure, transient=transient, usage=usage, turns=turns
        )

    try:
        stream = cast(AsyncGenerator[Any], query(prompt=prompt, options=options))
        async with asyncio.timeout_at(deadline), aclosing(stream) as it:
            async for msg in it:
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, ToolUseBlock):
                            uses[block.id] = _tool_call(block)
                if isinstance(msg, StreamEvent):
                    if msg.event.get("type") == "message_start":
                        call = calls.setdefault(str(msg.event["message"].get("id")), {})
                        _merge_usage(call, msg.event["message"].get("usage"))
                    elif msg.event.get("type") == "message_delta":
                        _merge_usage(call, msg.event.get("usage"))
                if isinstance(msg, ResultMessage):
                    if not options.include_partial_messages:
                        _merge_usage(calls.setdefault(f"result-{len(calls)}", {}), msg.usage)
                    if msg.is_error:
                        error = msg.result or msg.subtype
                        return ended(
                            None,
                            msg.total_cost_usd,
                            error,
                            turns=msg.num_turns,
                            infrastructure=msg.api_error_status is not None,
                            transient=_transient(msg.api_error_status, error),
                        )
                    # Callers read `error is None` as "the output is usable", so a missing output must be an error.
                    if options.output_format is not None and msg.structured_output is None:
                        return ended(
                            None,
                            msg.total_cost_usd,
                            "the session ended without schema-valid output",
                            turns=msg.num_turns,
                        )
                    return ended(msg.structured_output, msg.total_cost_usd, turns=msg.num_turns)
    except TimeoutError:
        return ended(None, None, f"timed out after {timeout:.0f}s", infrastructure=True)
    except CLINotFoundError as e:
        raise AgentUnavailable(str(e)) from e
    except CLIConnectionError as e:
        return ended(None, None, f"{type(e).__name__}: {e}", infrastructure=True)
    except ClaudeSDKError as e:
        return ended(None, None, f"{type(e).__name__}: {e}")
    return ended(None, None, "the session ended without a result")


def _transient(status: int | None, error: str) -> bool:
    return status in TRANSIENT_STATUSES or (status == 400 and any(m in error for m in TRANSIENT_400))


def _tool_call(block: Any) -> dict[str, str]:
    return {"tool": block.name} | {
        key: str(block.input[key])[:TOOL_TRACE_CHARS] for key in TOOL_TRACE_KEYS if key in block.input
    }


def _merge_usage(call: dict[str, int], usage: Mapping[str, Any] | None) -> None:
    for key, value in (usage or {}).items():
        if isinstance(value, int):
            call[key] = max(call.get(key, 0), value)


def _blocking(session: Callable[[], Coroutine[Any, Any, AgentResult]]) -> AgentResult:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(session())
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: asyncio.run(session())).result()
