"""The Harbor reference agent, which runs Coworker Bench's loop in the Harbor process.

The world is a compose service reachable by name only from inside the agent container. The loop's
MCP HTTP client therefore uses an injected httpx transport that relays each request through
`environment.exec`. Model calls happen in this process, where LiteLLM reads the model's host keys.
The package's instruction.md carries the whole opening prompt, split below on the
`<!-- kick-start -->` marker into the system turn and the kick-start user turn.

The gold world (CB_WORLD_GOLD) is booted for Harbor's oracle only, so this agent refuses to run in it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from coworker_bench.agent.models import AgentRunInput, AgentStatus, AgentTrajectoryOutput
from coworker_bench.agent.utils import decorators
from coworker_bench.agent.utils.error import is_provider_outage
from coworker_bench.agent.utils.settings import get_settings
from coworker_bench.harbor.relay import RELAY_PATH, SandboxHTTPTransport, relay_client_factory
from harbor.agents.base import BaseAgent
from harbor.agents.capabilities import AgentCapabilities
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import Trajectory

OUT_OF_TIME_END = "timeout"
OUTAGE_END = "outage"
CRASH_END = "crash"
LOOP_RECORD = "loop_trajectory.json"
GOLD_WORLD_ENV = "CB_WORLD_GOLD"
WORLD_SERVICE = "world"
KICK_START_MARKER = "<!-- kick-start -->"
FILESYSTEM_NOTE = (
    "Note: `/filesystem/`, your seat folder included, is the world's, not this container's. "
    "Read it with the world's filesystem tools (`filesystem_server_*`) and change files through the "
    "world's tools that write them (for example `code_execution_server_*`)."
)
ROUTING_KEYS = frozenset({"api_base", "api_key", "custom_llm_provider", "extra_headers"})


class ReferenceAgentOptions(BaseModel):
    """The loop's knobs and optional LiteLLM gateway routing, taken as Harbor `--ak` kwargs."""

    model_config = ConfigDict(extra="forbid")
    max_steps: int | None = Field(default=None, description="Maximum agent steps; defaults to the task's setting.")
    max_text_only_turns: int = Field(default=3, description="Text-only turns before the loop stops.")
    tool_call_timeout: int = Field(default=600, description="Seconds one tool call may take.")
    llm_response_timeout: int = Field(default=300, description="Seconds one model call may take.")
    timeout: int | None = Field(default=None, description="Seconds the whole episode may take.")
    extra_args: dict | None = Field(default=None, description="Extra LLM arguments, as JSON.")
    api_base: str | None = Field(default=None, description="Gateway endpoint for LiteLLM model calls.")
    api_key: str | None = Field(
        default=None, description="Gateway key; unset lets LiteLLM read the provider's env key."
    )
    gateway_headers: dict[str, str] | str | None = Field(
        default=None, description="Gateway headers as a mapping or JSON object."
    )
    custom_llm_provider: str | None = Field(default=None, description="LiteLLM provider used for the gateway endpoint.")


class TaskEnvError(RuntimeError):
    """The package's task settings are missing from the agent environment."""


class GoldWorldError(RuntimeError):
    """The gold world is set for a run by an agent that is not Harbor's oracle."""


def gold_world_set(env=os.environ) -> bool:
    """Whether `env` boots the gold world."""
    return env.get(GOLD_WORLD_ENV, "").strip().lower() in ("1", "true", "yes")


async def read_task_env(environment, name: str) -> str:
    """Read a task setting from the container's environment."""
    try:
        res = await environment.exec(f"printenv {name}")
    except Exception as e:  # noqa: BLE001 - the container or its exec channel failed
        raise TaskEnvError(f"could not read {name} from the agent's container: {e!r}") from e
    value = (res.stdout or "").strip()
    if not value:
        raise TaskEnvError(f"{name} is not set in the agent's container; re-package the task with `cb package`.")
    return value


def split_instruction(instruction: str) -> list[dict]:
    """Split a packaged system prompt and kick-start, or keep a plain instruction as one user message."""
    head, sep, tail = instruction.partition(KICK_START_MARKER)
    if not sep or not tail.removesuffix("\n").endswith(FILESYSTEM_NOTE):
        return [{"role": "user", "content": instruction}]
    return [
        {"role": "system", "content": head.removesuffix("\n\n")},
        {"role": "user", "content": tail.removeprefix("\n\n").removesuffix("\n")},
    ]


def _gateway_headers(value: dict[str, str] | str | None) -> dict[str, str]:
    if not value:
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as e:
            raise ValueError("gateway_headers must be a JSON object") from e
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise ValueError("gateway_headers must be a string-to-string mapping")
    return value


def _loop_extra_args(extra_args: dict | None) -> dict:
    """Drop LiteLLM routing keys from model args; the harness owns endpoint and credentials."""
    return {key: value for key, value in (extra_args or {}).items() if key not in ROUTING_KEYS}


class ReferenceAgent(BaseAgent):
    """Run the Coworker Bench LoopAgent in Harbor's host process."""

    options_model = ReferenceAgentOptions
    capabilities = AgentCapabilities(mcp_servers=True)

    @staticmethod
    def name() -> str:
        return "loop-agent"

    def version(self) -> str | None:
        return "0.5.0"

    async def setup(self, environment) -> None:
        helper = Path(__file__).parent / "container" / "http_relay.py"
        await environment.exec("mkdir -p /tmp/.coworker-bench")
        await environment.upload_file(helper, RELAY_PATH)

    async def run(self, instruction: str, environment, context: AgentContext) -> None:
        if gold_world_set():
            raise GoldWorldError(
                f"{GOLD_WORLD_ENV} is set, which boots the gold world for Harbor's oracle (-a oracle). "
                "Unset it to run this agent."
            )
        started = time.monotonic()
        trajectory_id = f"harbor_{uuid.uuid4().hex[:8]}"
        options = self.options if self.options is not None else ReferenceAgentOptions()
        model = self.model_name or await read_task_env(environment, "CB_AGENT_MODEL")
        max_steps = options.max_steps
        if max_steps is None:
            raw = await read_task_env(environment, "CB_MAX_STEPS")
            try:
                max_steps = int(raw)
            except ValueError:
                raise TaskEnvError(f"CB_MAX_STEPS is not an integer: {raw!r}") from None
        extra_args = options.extra_args
        if extra_args is None:
            raw = await read_task_env(environment, "CB_AGENT_EXTRA_ARGS")
            try:
                extra_args = json.loads(raw)
            except ValueError:
                raise TaskEnvError(f"CB_AGENT_EXTRA_ARGS is not JSON: {raw!r}") from None
            if not isinstance(extra_args, dict):
                raise TaskEnvError(f"CB_AGENT_EXTRA_ARGS is not a JSON object: {raw!r}")
        timeout = options.timeout
        if timeout is None:
            raw = await read_task_env(environment, "CB_LOOP_TIMEOUT_SEC")
            try:
                timeout = int(raw)
            except ValueError:
                raise TaskEnvError(f"CB_LOOP_TIMEOUT_SEC is not an integer: {raw!r}") from None
        world_mcp = next(
            (
                getattr(server, "url", None)
                for server in getattr(self, "mcp_servers", [])
                if getattr(server, "url", None)
            ),
            None,
        ) or await read_task_env(environment, "CB_WORLD_MCP_URL")
        routing = self.gateway_routing(options)
        settings = get_settings()
        if "api_base" not in routing and not (settings.LITELLM_PROXY_API_BASE and settings.LITELLM_PROXY_API_KEY):
            # a gateway route or the LiteLLM proxy owns the credentials; --ae is for direct provider calls
            for key, value in self._extra_env_connection(model, options).items():
                routing.setdefault(key, value)
        args = _loop_extra_args(extra_args)
        run_input = AgentRunInput(
            trajectory_id=trajectory_id,
            initial_messages=split_instruction(instruction),
            mcp_gateway_url=world_mcp,
            orchestrator_model=model,
            orchestrator_extra_args=args,
            agent_config_values={
                "max_steps": max_steps,
                "max_text_only_turns": options.max_text_only_turns,
                "tool_call_timeout": options.tool_call_timeout,
                "llm_response_timeout": options.llm_response_timeout,
                "timeout": timeout,
            },
        )
        log_dir = Path(self.logs_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "runner.log"
        output: AgentTrajectoryOutput | None = None
        last_failure: Exception | None = None
        (log_dir / "provider_state.json").write_text(json.dumps({"outage": False, "error": None}), encoding="utf-8")

        def observe(failure: Exception | None) -> None:
            nonlocal last_failure
            last_failure = failure
            state = {
                "outage": failure is not None and is_provider_outage(failure),
                "error": None if failure is None else repr(failure)[:500],
            }
            (log_dir / "provider_state.json").write_text(json.dumps(state), encoding="utf-8")

        file_sink = logger.add(
            log_path,
            level="DEBUG",
            enqueue=False,
            filter=lambda record: record["extra"].get("trajectory_id") == trajectory_id,
        )
        observer_token = decorators.llm_try_observer_ctx.set(observe)
        try:
            from coworker_bench.agent.loop_agent.main import run as run_loop

            with logger.contextualize(trajectory_id=trajectory_id):
                result = await run_loop(
                    run_input, httpx_client_factory=relay_client_factory(environment), llm_routing=routing
                )
            if result.status == AgentStatus.CANCELLED:
                ended = OUTAGE_END if last_failure is not None and is_provider_outage(last_failure) else OUT_OF_TIME_END
                result = AgentTrajectoryOutput(
                    messages=result.messages,
                    status=result.status,
                    time_elapsed=result.time_elapsed,
                    error=result.error,
                    limit="timeout",
                    fault="provider" if ended == OUTAGE_END else None,
                    usage=result.usage,
                )
            else:
                ended = result.ended
            # write the record before anything waits on the world, so a later cancel keeps it
            output = result
            self._model = model
            self._trajectory_id = trajectory_id
            self._write_record(result, log_dir)
            await self._report_end(environment, world_mcp, ended)
            output = await self._attach_coworkers(output, environment, world_mcp, log_dir)
            self.populate_context_post_run(context)
        except asyncio.CancelledError:
            if output is None:
                # the loop never returned, so there is nothing to keep, and the coworkers' turns
                # are not fetched because Harbor has already cancelled the task
                ended = OUTAGE_END if last_failure is not None and is_provider_outage(last_failure) else OUT_OF_TIME_END
                await self._report_end(environment, world_mcp, ended)
                output = AgentTrajectoryOutput(
                    messages=[],
                    status=AgentStatus.CANCELLED,
                    time_elapsed=time.monotonic() - started,
                    limit="timeout",
                    fault="provider" if ended == OUTAGE_END else None,
                )
                self._write_record(output, log_dir)
            self._model = model
            self._trajectory_id = trajectory_id
            self.populate_context_post_run(context)
            raise
        except BaseException:
            await self._report_end(environment, world_mcp, CRASH_END)
            raise
        finally:
            decorators.llm_try_observer_ctx.reset(observer_token)
            logger.remove(file_sink)
            if output is not None:
                self._write_record(output, log_dir)
            try:
                await self._upload_logs_to_container(environment, log_dir)
            except Exception as e:  # noqa: BLE001 - artifact transfer cannot replace the run result
                self.logger.warning(f"could not upload the run artifacts to the agent container: {e!r}")

    async def _upload_logs_to_container(self, environment, logs_dir: Path) -> None:
        await environment.exec("mkdir -p /logs/agent")
        for name in ("trajectory.json", LOOP_RECORD, "runner.log", "provider_state.json"):
            path = logs_dir / name
            if path.is_file():
                await environment.upload_file(path, f"/logs/agent/{name}")

    @staticmethod
    def _write_record(output: AgentTrajectoryOutput, logs_dir: Path) -> None:
        (logs_dir / LOOP_RECORD).write_text(output.model_dump_json(indent=2), encoding="utf-8")

    def populate_context_post_run(self, context: AgentContext) -> None:
        trajectory = self.convert_trajectory(Path(self.logs_dir))
        if trajectory is None:
            return
        (Path(self.logs_dir) / "trajectory.json").write_text(
            json.dumps(trajectory.to_json_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        metrics = trajectory.final_metrics
        if metrics is not None:
            context.cost_usd = metrics.total_cost_usd
            context.n_input_tokens = metrics.total_prompt_tokens or 0
            context.n_cache_tokens = metrics.total_cached_tokens or 0
            context.n_output_tokens = metrics.total_completion_tokens or 0

    def convert_trajectory(self, logs_dir: Path) -> Trajectory | None:
        record_path = Path(logs_dir) / LOOP_RECORD
        if not record_path.is_file():
            return None
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
            trajectory = trajectory_from_record(
                record,
                model=getattr(self, "_model", None) or self.model_name,
                session_id=getattr(self, "_trajectory_id", None),
            )
            return Trajectory.model_validate(trajectory) if trajectory["steps"] else None
        except (OSError, ValueError, TypeError, KeyError) as e:
            self.logger.warning(f"could not rewrite the loop's record as ATIF: {e!r}")
            return None

    def gateway_routing(self, options: ReferenceAgentOptions) -> dict:
        """The LiteLLM kwargs a `--ak api_base=` run forces. A subclass can override this to resolve its gateway key."""
        if not options.api_base:
            return {}
        routing = {"api_base": options.api_base, "extra_headers": _gateway_headers(options.gateway_headers)}
        if options.custom_llm_provider:
            routing["custom_llm_provider"] = options.custom_llm_provider
        if options.api_key:
            routing["api_key"] = options.api_key
        return routing

    def _extra_env_connection(self, model: str, options: ReferenceAgentOptions) -> dict:
        """The `--ae` settings for the run's provider, as LiteLLM call kwargs.

        Resolved per trial because mutating os.environ would race other trials in this process."""
        extra_env = getattr(self, "_extra_env", {}) or {}
        if not extra_env:
            return {}
        from litellm import get_llm_provider

        from harbor.agents.agent_auth_resolution import PROVIDERS

        try:
            _model_id, provider, _key, _base = get_llm_provider(model, custom_llm_provider=options.custom_llm_provider)
        except Exception:  # noqa: BLE001 - an alias LiteLLM cannot resolve
            return {}
        access = PROVIDERS.get(provider)
        key_names = list(access.api_key_candidate_names) if access else []
        base_names = list(access.base_url_candidate_names) if access else []
        if provider and not key_names:
            key_names = [f"{provider.upper()}_API_KEY"]
        kwargs = {}
        for name in key_names:
            if extra_env.get(name):
                kwargs["api_key"] = str(extra_env[name])
                break
        for name in base_names:
            if extra_env.get(name):
                kwargs["api_base"] = str(extra_env[name])
                break
        if provider == "azure" and extra_env.get("AZURE_API_VERSION"):
            kwargs["api_version"] = str(extra_env["AZURE_API_VERSION"])
        return kwargs

    async def _report_end(self, environment, world_mcp: str, ended: str) -> None:
        """Tell the world how the run ended, from inside the world's service.

        An ending that voids the run (outage, crash) is only accepted from the world's own loopback
        (`accepted_end` in environment/server.py). Without a service exec, the post goes through
        `main`'s relay and a voiding ending is recorded as unreported."""
        parts = urlsplit(world_mcp)
        body = json.dumps({"ended": ended})
        try:
            await environment.service_exec(
                _curl_command(f"http://127.0.0.1:{parts.port or 8080}/data/finalize", method="POST", body=body),
                service=WORLD_SERVICE,
            )
            return
        except Exception as e:  # noqa: BLE001 - fall back to posting from main
            self.logger.warning(f"could not post the run's end from the world's service ({e!r}); posting it from main")
        transport = SandboxHTTPTransport(environment)
        request = httpx.Request(
            "POST",
            _finalize_url(world_mcp),
            headers={"Content-Type": "application/json"},
            content=body.encode(),
        )
        try:
            await transport.handle_async_request(request)
        except Exception as relay_error:  # noqa: BLE001 - reporting is best effort after the run ended
            self.logger.warning(f"could not tell the world the run ended ({ended}): {relay_error!r}")

    async def _attach_coworkers(self, output: AgentTrajectoryOutput, environment, world_mcp: str, log_dir: Path):
        """`output` with the coworkers' turns added and written to the record, if the world returns them."""
        if (record := await self._fetch_coworkers(environment, world_mcp)) is None:
            return output
        output = output.model_copy(update={"coworkers": record})
        self._write_record(output, log_dir)
        return output

    async def _fetch_coworkers(self, environment, world_mcp: str) -> dict | None:
        """The coworkers' turns from the world's /data/coworkers, which answers loopback only.

        The world answers 409 until its final snapshot is written, so this polls until 200 or
        COWORKERS_WAIT_SECONDS. A failure leaves the turns out of the transcript and never fails the run."""
        url = f"http://127.0.0.1:{urlsplit(world_mcp).port or 8080}/data/coworkers"
        deadline = time.monotonic() + COWORKERS_WAIT_SECONDS
        while True:
            try:
                answer = await environment.service_exec(
                    _curl_command(url, max_time=COWORKERS_CURL_SECONDS, write_out="\\n%{http_code}"),
                    service=WORLD_SERVICE,
                )
                if getattr(answer, "return_code", 0):
                    # without --fail, curl exits non-zero only on a transport failure; a 409 exits 0
                    raise ConnectionError(
                        f"curl exited {answer.return_code}: {(getattr(answer, 'stderr', '') or '')[-200:]}"
                    )
                body, status = _split_status(getattr(answer, "stdout", "") or "")
            except asyncio.CancelledError:
                raise
            except AttributeError as e:
                # no service exec: the route is loopback-only, so there is nowhere else to ask
                self.logger.warning(f"could not read the coworkers' turns: {e!r}")
                return None
            except (ConnectionError, OSError, TimeoutError) as e:
                # not reachable yet: poll again until the deadline
                self.logger.warning(f"could not reach the world for the coworkers' turns ({e!r}); trying again")
                body, status = "", "409"
            except Exception as e:  # noqa: BLE001 - best effort: the run result never depends on this fetch
                self.logger.warning(
                    f"could not read the coworkers' turns ({type(e).__name__}: {e}); left out of the transcript"
                )
                return None
            if status == "200":
                try:
                    record = json.loads(body)
                except ValueError as e:
                    self.logger.warning(f"the world's coworker record is not JSON ({e!r}); left out of the transcript")
                    return None
                if not isinstance(record, dict) or not record.get("schema"):
                    self.logger.warning("the world's coworker record is not a record; left out of the transcript")
                    return None
                return record
            if status != "409":
                self.logger.warning(
                    f"the world answered {status or 'nothing'} for the coworkers' turns: {body[:200]!r}"
                )
                return None
            if time.monotonic() >= deadline:
                self.logger.warning(
                    f"the world had not written its final snapshot after {COWORKERS_WAIT_SECONDS} s; "
                    "the coworkers' turns are left out of the transcript"
                )
                return None
            await asyncio.sleep(COWORKERS_POLL_SECONDS)


# The wait fits inside the 300 s grace between the loop's deadline and the task's agent timeout, next
# to the 30 s finalize curl and the record writes. The agent timeout never reaches this harness, so
# the budget is this constant, not a remainder.
COWORKERS_WAIT_SECONDS = 150
COWORKERS_POLL_SECONDS = 5
COWORKERS_CURL_SECONDS = 60


def _split_status(stdout: str) -> tuple[str, str]:
    """(body, HTTP status) from a curl run with `--write-out '\\n%{http_code}'`."""
    body, _, status = stdout.rstrip("\n").rpartition("\n")
    return body, status.strip()


def _curl_command(
    url: str, *, method: str = "GET", body: str | None = None, max_time: int = 30, write_out: str | None = None
) -> str:
    """The curl run inside the world's service against `url`, never through a proxy.

    `write_out` puts the HTTP status on a last line so a 409 is told from a failure."""
    args = ["curl", "--noproxy", "*", "--connect-timeout", "5", "--max-time", str(max_time), "--silent", "--show-error"]
    if method != "GET":
        args += ["-X", method]
    if body is not None:
        args += ["-H", "Content-Type: application/json", "-d", body]
    if write_out is not None:
        args += ["--write-out", write_out]
    return " ".join(shlex.quote(a) for a in [*args, url])


def _finalize_url(mcp_url: str) -> str:
    parts = urlsplit(mcp_url)
    return f"{parts.scheme}://{parts.netloc}/data/finalize"


ATIF_SCHEMA_VERSION = "ATIF-v1.7"
AGENT_NAME = "coworker-bench-loop"
AGENT_VERSION = "1"


def _text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
    return "" if content is None else str(content)


def _arguments(raw: object) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else None
    except json.JSONDecodeError:
        parsed = None
    return parsed if isinstance(parsed, dict) else {"_raw": raw}


def _metrics(call: object) -> dict | None:
    if not isinstance(call, dict):
        return None
    return (
        _present({k: call.get(k) for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "cost_usd")}) or None
    )


def _present(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def trajectory_from_record(record: dict, *, model: str | None, session_id: str | None = None) -> dict:
    """Convert the loop's record to Harbor's ATIF trajectory."""
    messages = record.get("messages") or []
    usage = record.get("usage") or {}
    calls = usage.get("call_log") or []
    assistant_count = sum(1 for m in messages if isinstance(m, dict) and m.get("role") == "assistant")
    call_metrics = iter(calls) if len(calls) == assistant_count else iter(())
    steps: list[dict] = []
    for message in messages:
        role = message.get("role") if isinstance(message, dict) else getattr(message, "role", None)
        if role == "assistant":
            tool_calls = [
                {
                    "tool_call_id": tc.get("id") or f"call_{i}",
                    "function_name": tc["function"]["name"],
                    "arguments": _arguments(tc["function"].get("arguments")),
                }
                for i, tc in enumerate(message.get("tool_calls") or [])
            ]
            reasoning = (
                message.get("reasoning_content")
                or "\n".join(b.get("thinking", "") for b in message.get("thinking_blocks") or [] if isinstance(b, dict))
                or None
            )
            steps.append(
                _present(
                    {
                        "step_id": len(steps) + 1,
                        "source": "agent",
                        "message": _text(message.get("content")) or "[tool call]",
                        "reasoning_content": reasoning,
                        "tool_calls": tool_calls or None,
                        "metrics": _metrics(next(call_metrics, None)),
                    }
                )
            )
        elif role == "tool":
            result = _present(
                {"source_call_id": message.get("tool_call_id"), "content": _text(message.get("content")) or None}
            )
            if steps and steps[-1]["source"] == "agent":
                steps[-1].setdefault("observation", {"results": []})["results"].append(result)
            else:
                steps.append({"step_id": len(steps) + 1, "source": "system", "message": result.get("content", "")})
        else:
            steps.append(
                {
                    "step_id": len(steps) + 1,
                    "source": "system" if role == "system" else "user",
                    "message": _text(
                        message.get("content") if isinstance(message, dict) else getattr(message, "content", "")
                    ),
                }
            )
    extra = {k: usage[k] for k in ("reasoning_tokens", "cache_creation_tokens", "compaction_count") if k in usage}
    extra |= {
        k: record[k]
        for k in ("status", "ended", "time_elapsed", "error", "limit", "fault")
        if record.get(k) is not None
    }
    if isinstance(record.get("coworkers"), dict):
        extra["coworkers"] = record["coworkers"]
    return _present(
        {
            "schema_version": ATIF_SCHEMA_VERSION,
            "session_id": session_id,
            "agent": _present({"name": AGENT_NAME, "version": AGENT_VERSION, "model_name": model}),
            "steps": steps,
            "final_metrics": _present(
                {
                    "total_prompt_tokens": usage.get("prompt_tokens"),
                    "total_completion_tokens": usage.get("completion_tokens"),
                    "total_cached_tokens": usage.get("cached_tokens"),
                    "total_cost_usd": usage.get("cost_usd"),
                    "total_steps": len(steps),
                    "extra": extra or None,
                }
            ),
        }
    )
