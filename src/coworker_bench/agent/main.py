"""Run one agent loop against the world's MCP gateway and write its trajectory.

The target agent is run by src/coworker_bench/harbor/agent.py; each coworker turn by the coordinator
(src/coworker_bench/environment/coordinator/state/store.py), which reads the output file back.
"""

import argparse
import asyncio
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, cast
from urllib.parse import urlsplit

from loguru import logger

from coworker_bench.agent.models import (
    AgentConfig,
    AgentRunInput,
    AgentStatus,
    AgentTrajectoryOutput,
    LitellmInputMessage,
)
from coworker_bench.agent.registry import get_agent_impl
from coworker_bench.agent.utils import decorators
from coworker_bench.agent.utils.error import is_provider_outage, timed_out_status
from coworker_bench.agent.utils.logging.main import setup_logger, teardown_logger
from coworker_bench.agent.utils.settings import get_settings


async def main(
    trajectory_id: str,
    initial_messages: list[dict[str, Any]],
    mcp_gateway_url: str | None,
    agent_config: AgentConfig,
    orchestrator_model: str,
    orchestrator_extra_args: dict[str, Any] | None,
    mcp_gateway_actor_id: str | None = None,
) -> AgentTrajectoryOutput:
    settings = get_settings()
    agent_impl = get_agent_impl(agent_config.agent_config_id)
    run_input = AgentRunInput(
        trajectory_id=trajectory_id,
        initial_messages=cast(list[LitellmInputMessage], initial_messages),
        mcp_gateway_url=mcp_gateway_url,
        mcp_gateway_actor_id=mcp_gateway_actor_id,
        orchestrator_model=orchestrator_model,
        orchestrator_extra_args=orchestrator_extra_args,
        agent_config_values=agent_config.agent_config_values,
    )

    with logger.contextualize(trajectory_id=trajectory_id):
        logger.info(f"Running model {orchestrator_model} with agent {agent_config.agent_name}")
        try:
            async with asyncio.timeout(settings.AGENT_TIMEOUT_SECONDS):
                output = await agent_impl(run_input)
        except TimeoutError:
            logger.error(f"Agent timed out after {settings.AGENT_TIMEOUT_SECONDS} seconds")
            status, error = timed_out_status()
            output = AgentTrajectoryOutput(
                messages=[],
                status=status,
                time_elapsed=float(settings.AGENT_TIMEOUT_SECONDS),
                error=error,
                limit="timeout",
                fault="provider" if status == AgentStatus.ERROR else None,
            )
        except asyncio.CancelledError:
            logger.error("Agent was cancelled externally")
            output = AgentTrajectoryOutput(messages=[], status=AgentStatus.CANCELLED, time_elapsed=0.0)
        except Exception as e:
            logger.error(f"Error running agent: {e!r}")
            output = AgentTrajectoryOutput(messages=[], status=AgentStatus.ERROR, time_elapsed=0.0)

        logger.info(f"Agent run finished with status {output.status}")
        return output


FINALIZE_PATH = "/data/finalize"
# The world holds the request until its snapshot is written, but records the run end on arrival, so the answer is not needed.
REPORT_END_TIMEOUT_SECONDS = 30


def finalize_url(mcp_gateway_url: str) -> str:
    """The world's finalize endpoint, on the same host as its MCP gateway."""
    parts = urlsplit(mcp_gateway_url)
    return f"{parts.scheme}://{parts.netloc}{FINALIZE_PATH}"


def report_end(output: AgentTrajectoryOutput, mcp_gateway_url: str) -> bool:
    """Tell the world how the run ended, so an outage or a crash is not graded as the agent's failure.

    Posts to `/data/finalize`, straight to the world and never through a proxy. A sign-off or day end the
    world already recorded outranks this. A failure is logged, not raised: the collect step asks for the snapshot anyway.
    """
    url = finalize_url(mcp_gateway_url)
    request = urllib.request.Request(
        url,
        data=json.dumps({"ended": output.ended}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=REPORT_END_TIMEOUT_SECONDS):
            pass
    except (urllib.error.URLError, OSError) as e:
        logger.warning(f"could not tell the world the run ended ({output.ended}): {e!r}")
        return False
    logger.info(f"told the world the run ended: {output.ended}")
    return True


# Names the file holding the last model call's outcome. The harness reads it when Harbor stops the run
# for time (harbor/agent.py, PROVIDER_STATE_ENV), so a run that timed out during a provider failure ends as an outage.
PROVIDER_STATE_ENV = "CB_PROVIDER_STATE_FILE"


def provider_state_writer(path: str) -> Callable[[Exception | None], None]:
    """An observer for `decorators.llm_try_observer` that writes `{"outage": bool, "error": str|None}` to `path` after each try.

    The file is replaced whole, so a reader never sees half of it."""

    def write(failure: Exception | None) -> None:
        state = {
            "outage": failure is not None and is_provider_outage(failure),
            "error": None if failure is None else repr(failure)[:500],
        }
        tmp = f"{path}.tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, path)

    return write


def _read_json(path: str | None) -> Any:
    if not path:
        return None
    with open(path) as f:
        return json.load(f)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run agent")
    parser.add_argument("--trajectory-id", required=True)
    parser.add_argument("--initial-messages", required=True, help="JSON file: the opening messages")
    parser.add_argument("--mcp-gateway-url", required=True)
    parser.add_argument("--mcp-gateway-actor-id", default="", help="the caller's actor id (coworkers)")
    parser.add_argument("--agent-config", required=True, help="JSON file: AgentConfig")
    parser.add_argument("--orchestrator-model", required=True)
    parser.add_argument("--orchestrator-extra-args", help="JSON file: extra LLM arguments")
    parser.add_argument("--output", help="where to write the trajectory JSON")
    parser.add_argument(
        "--report-end",
        action="store_true",
        help="after the run, POST how it ended to the world's /data/finalize "
        "(the target agent's run; a coworker's turn does not)",
    )
    args = parser.parse_args()

    with open(args.agent_config) as f:
        agent_config = AgentConfig.model_validate_json(f.read())

    if state_file := os.environ.get(PROVIDER_STATE_ENV):
        decorators.llm_try_observer = provider_state_writer(state_file)

    async def run_cli() -> AgentTrajectoryOutput:
        setup_logger()
        try:
            return await main(
                trajectory_id=args.trajectory_id,
                initial_messages=_read_json(args.initial_messages),
                mcp_gateway_url=args.mcp_gateway_url,
                mcp_gateway_actor_id=args.mcp_gateway_actor_id or None,
                agent_config=agent_config,
                orchestrator_model=args.orchestrator_model,
                orchestrator_extra_args=_read_json(args.orchestrator_extra_args),
            )
        finally:
            await teardown_logger()

    result = asyncio.run(run_cli())
    if args.output:
        with open(args.output, "w") as f:
            f.write(result.model_dump_json(indent=2))
    if args.report_end:
        report_end(result, args.mcp_gateway_url)
