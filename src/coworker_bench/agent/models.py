"""The run's contract: the agent_config.json it reads, its input and its trajectory output.

The coordinator writes the same shapes for coworkers (src/coworker_bench/environment/coordinator/agents/models.py).
"""

from collections.abc import Awaitable, Callable, Iterator
from enum import StrEnum
from typing import Any, Literal

from litellm.types.llms.openai import AllMessageValues
from litellm.types.utils import Message
from openai.types.responses.easy_input_message_param import EasyInputMessageParam
from pydantic import BaseModel, SerializeAsAny, computed_field, field_validator

from coworker_bench.agent.normalize import normalize_messages_for_report

LitellmInputMessage = AllMessageValues
LitellmResponsesInputMessage = EasyInputMessageParam
LitellmOutputMessage = Message
LitellmAnyMessage = LitellmInputMessage | LitellmResponsesInputMessage | LitellmOutputMessage


def get_msg_content(msg: LitellmAnyMessage) -> Any:
    """Content of a TypedDict or Pydantic message."""
    if isinstance(msg, Message):
        return msg.content
    return msg.get("content")


def get_msg_attr(msg: LitellmAnyMessage, key: str, default: Any = None) -> Any:
    """An attribute of a TypedDict or Pydantic message."""
    if isinstance(msg, Message):
        return getattr(msg, key, default)
    return msg.get(key, default)


class AgentStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
    ERROR = "error"


class AgentRunInput(BaseModel):
    """Input to an agent implementation."""

    trajectory_id: str

    # Really list[LitellmInputMessage]; typed Any because of https://github.com/pydantic/pydantic/issues/9541.
    initial_messages: list[Any]

    mcp_gateway_url: str | None
    # Sent as `Authorization: Bearer <actor id>`, which the world reads as the caller's identity. None is the target agent.
    mcp_gateway_actor_id: str | None = None
    orchestrator_model: str
    orchestrator_extra_args: dict[str, Any] | None
    agent_config_values: dict[str, Any]


class AgentTrajectoryOutput(BaseModel):
    """Output from an agent run."""

    # SerializeAsAny avoids union mismatch warnings and keeps tool_calls in model_dump_json().
    messages: SerializeAsAny[list[LitellmAnyMessage]]
    output: dict[str, Any] | None = None
    status: AgentStatus
    time_elapsed: float
    usage: dict[str, Any] | None = None
    error: str | None = None
    limit: Literal["step_cap", "timeout"] | None = None
    # Whose failure ended the run early, if not the harness's: the provider, or the model itself
    # (a full context window, a request the model API rejects).
    fault: Literal["provider", "model"] | None = None
    # The coworkers' turns the world handed back once the run ended (coworker_record.py); None when not fetched.
    coworkers: dict[str, Any] | None = None

    @computed_field
    @property
    def ended(self) -> Literal["stopped", "step_cap", "timeout", "outage", "error", "crash"]:
        """How the run ended, as the world's run-end record takes it from the runner.

        `outage` is a provider failure, even one that ran the clock out. `error` is the model failing,
        which is the agent's own. `crash` is the harness.
        """
        if self.status == AgentStatus.COMPLETED:
            return "stopped"
        if self.fault == "provider":
            return "outage"
        if self.fault == "model":
            return "error"
        return self.limit or "crash"

    @field_validator("messages", mode="before")
    @classmethod
    def _normalize_messages(cls, messages: Any) -> Any:
        """Strip image blocks from tool messages so every serialization works, including the coworker history replayed from output.json.

        Must be `mode="before"`: after validation Pydantic wraps tool content in a `ValidatorIterator`,
        which the normalizer cannot inspect.
        """
        if not isinstance(messages, list):
            return messages
        return normalize_messages_for_report(messages)

    @field_validator("messages", mode="after")
    @classmethod
    def _materialize_content(cls, messages: list[LitellmAnyMessage]) -> list[LitellmAnyMessage]:
        """Keep tool results reusable across the checkpoint, coworker and final trajectory writes."""
        for message in messages:
            # Pydantic validates Iterable content lazily. The first JSON dump would exhaust it.
            if isinstance(message, dict) and isinstance(content := message.get("content"), Iterator):
                message["content"] = list(content)
        return messages


AgentImpl = Callable[[AgentRunInput], Awaitable[AgentTrajectoryOutput]]


class AgentConfig(BaseModel):
    agent_config_id: str
    agent_name: str
    agent_config_values: dict[str, Any]
