"""Models for coworker agent configs and run records."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# Tool calls carry "actor_id" metadata: "target_agent" for the target agent, the coworker's id for a
# coworker, "coordinator" for the coordinator.
TOOL_CALL_ACTOR_KEY = "actor_id"
TARGET_AGENT_ACTOR_ID_VALUE = "target_agent"
COORDINATOR_ACTOR_ID_VALUE = "coordinator"


class AgentConfig(BaseModel):
    """Which agent loop runs a coworker's turn; `agent_config_values` is the loop's own and stays open."""

    model_config = ConfigDict(extra="forbid")

    agent_config_id: str  # Which agent implementation (e.g., "loop_agent")
    agent_name: str  # Human-readable name (e.g., "Fast Loop Agent")
    agent_config_values: dict[str, Any]  # Agent-specific configuration values


class AgentRunInput(BaseModel):
    """What the coordinator hands one coworker turn of the agent runner (src/coworker_bench/agent/main.py)."""

    trajectory_id: str
    initial_messages: list[Any]
    mcp_gateway_url: str | None
    mcp_gateway_actor_id: str | None = None
    orchestrator_model: str
    orchestrator_extra_args: dict[str, Any] | None
    agent_config_values: dict[str, Any]


class VCAHarnessConfigEnriched(BaseModel):
    """How one coworker's turns run: the agent loop, its limits, and the model. Unknown keys are refused."""

    model_config = ConfigDict(extra="forbid")

    orchestrator_model: str
    agent_config: AgentConfig
    orchestrator_extra_args: dict[str, Any] | None = None


class VirtualCoworkerAgent(BaseModel):
    """One live coworker in the compiled config. Unknown keys are refused."""

    model_config = ConfigDict(extra="forbid")

    actor_id: str
    # Template with {files}, {persona} and {instructions} slots; vca_prompt.build_vca_turn_system_prompt fills them.
    system_prompt: str
    persona: str
    instructions: str
    env: dict[str, str] = Field(default_factory=dict)
    vca_harness_config: VCAHarnessConfigEnriched
    # Written by the compiler; the coordinator does not read it.
    carry_state: bool = False
    # Generated at compile (coworker_bench.compiler.prompt.fs_surface_lines); fills the {files} slot.
    filesystem_surface: str = ""


AgentRunStatus = Literal["running", "completed", "failed"]


class AgentRunRecord(BaseModel):
    run_id: str
    status: AgentRunStatus
    started_at: str
    completed_at: str | None = None
    error: str | None = None
    # False for a turn that failed before taking its inbox: its mail is offered again, and a later
    # turn that saw this transcript could take that mail as already handled.
    in_history: bool = True
