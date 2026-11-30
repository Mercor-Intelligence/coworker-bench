"""The coordinator's config: what `coordinator_state/config/config.json` holds.

The compiler builds these models and writes their dump; the coordinator reads the file back at boot.
Every model forbids unknown keys, so a misspelled key fails the compile. This module and the model
modules it imports use only the standard library and pydantic, so the compiler can import them.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, PositiveFloat

from ..agents.models import VirtualCoworkerAgent
from ..checkpoints.models import (
    Checkpoint,
    default_checkpoints,
)
from ..deliveries import DeliveriesConfig
from ..events.models import (
    EventDefinition,
)
from ..tool_audience import DEFAULT_TARGET_HARNESS

ClockMode = Literal["real", "virtual"]


class ClockConfig(BaseModel):
    """Declared clock mode for a task, applied at ``Coordinator.start()``."""

    # `_auto_injected` / `_note` load by name or alias: the coordinator stores the booted config by field name.
    model_config = ConfigDict(extra="forbid", validate_by_name=True, validate_by_alias=True)

    mode: ClockMode = "real"
    # ISO 8601 start of virtual time; defaults to now.
    start_time: str | None = None
    # ISO 8601 end of the day. With None only the agent's sign_off (or the step budget) ends it.
    end_time: str | None = None
    # The world's IANA zone (e.g. America/New_York); a time with no zone is a wall time in it.
    # None: the apps use the clock's fixed UTC offset.
    time_zone: str | None = None
    # Notes for a reader of the build; the coordinator ignores them.
    auto_injected: bool | None = Field(default=None, alias="_auto_injected")
    note: str | None = Field(default=None, alias="_note")


class ReasoningTimeConfig(BaseModel):
    """Simulated thinking time between target tool calls."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    # fixed: every target call costs `seconds`.
    # real: the runner reports the model call's measured duration.
    # tokens: the runner reports output tokens, divided by `tokens_per_second`.
    mode: Literal["fixed", "real", "tokens"] = "fixed"
    seconds: NonNegativeFloat = 30.0
    # Missing runner data is an error in `tokens` mode; there is no fallback rate.
    tokens_per_second: PositiveFloat = 30.0
    # Ceiling on one charge; None means uncapped.
    max_seconds: NonNegativeFloat | None = None


class ToolTimeConfig(BaseModel):
    """Simulated time spent inside a target tool dispatch."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    # fixed charges `seconds`; real uses the coordinator's dispatch duration.
    mode: Literal["fixed", "real"] = "fixed"
    seconds: NonNegativeFloat = 0.0
    # Dispatches are bounded by the gateway's tool-call timeout, so there is no cap here.


class TimeModelConfig(BaseModel):
    """The target's costed time policy for a run."""

    model_config = ConfigDict(extra="forbid")

    reasoning: ReasoningTimeConfig = Field(default_factory=ReasoningTimeConfig)
    tools: ToolTimeConfig = Field(default_factory=ToolTimeConfig)
    # Live agents may be required to use `wait(seconds)`; scripted golds keep `await_next`.
    allow_await_next: bool = True


class CoordinatorConfig(BaseModel):
    """The whole config. Unknown keys are refused, here and in every section below."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    agents: dict[str, VirtualCoworkerAgent] = Field(default_factory=dict)
    checkpoints: list[Checkpoint] = Field(default_factory=default_checkpoints)
    events: list[EventDefinition] = Field(default_factory=list)
    # None: reactive wakes come only from authored events.
    deliveries: DeliveriesConfig | None = None
    # None leaves the clock in real mode.
    clock: ClockConfig | None = None
    # Stamped by compile, and by `compiler.gold_leaves.prepare_leaf` for a gold run. A build that does
    # not say gets the live agent's surface, never the driver's.
    target_harness: str = DEFAULT_TARGET_HARNESS
    time_model: TimeModelConfig = Field(default_factory=TimeModelConfig)

    def model_dump_log_json(self) -> str:
        return self.model_dump_json(exclude={"agents": {"__all__": {"env", "vca_harness_config"}}})
