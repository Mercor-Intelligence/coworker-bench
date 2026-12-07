"""The agent loops a run can name in agent_config.json."""

from coworker_bench.agent.loop_agent.main import run as loop_agent_run
from coworker_bench.agent.models import AgentImpl
from coworker_bench.agent.scripted_agent.main import run as scripted_agent_run

AGENTS: dict[str, AgentImpl] = {
    "loop_agent": loop_agent_run,
    "scripted_agent": scripted_agent_run,
}


def get_agent_impl(agent_config_id: str) -> AgentImpl:
    if agent_config_id not in AGENTS:
        raise ValueError(f"Unknown agent config ID: {agent_config_id!r} (known: {sorted(AGENTS)})")
    return AGENTS[agent_config_id]
