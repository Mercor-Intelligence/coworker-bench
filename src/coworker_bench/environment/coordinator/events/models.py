"""Events: a trigger (the condition) plus actions (invoke a coworker or call a tool).

Every model forbids unknown keys, so a misspelled key fails when the compiler builds the config."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeFloat,
    PositiveInt,
)

# `contains_any`: the observed list holds at least one of the values (mail to a person or to a list they are on).
ToolCallArgumentOperator = Literal["equals", "contains", "contains_any"]


class ToolCallArgumentCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: list[str | int] = Field(min_length=1)
    operator: ToolCallArgumentOperator
    value: JsonValue | None = None


class ToolCallSelector(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: str | None = None
    tool_name: str | None = None
    # Several tools counted together: "the agent's 2nd mail" counts a send and a reply alike.
    tool_names: list[str] | None = None
    argument_conditions: list[ToolCallArgumentCondition] = Field(default_factory=list)


ToolCallCountEventTriggerType = Literal["tool_call_count"]
PhysicalTimeElapsedEventTriggerType = Literal["physical_time_elapsed"]
PrimitiveEventTriggerType = ToolCallCountEventTriggerType | PhysicalTimeElapsedEventTriggerType


class ToolCallCountEventTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ToolCallCountEventTriggerType = "tool_call_count"
    count: PositiveInt
    selector: ToolCallSelector = Field(default_factory=ToolCallSelector)


class PhysicalTimeElapsedEventTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: PhysicalTimeElapsedEventTriggerType = "physical_time_elapsed"
    after_seconds: NonNegativeFloat


PrimitiveEventTrigger = Annotated[
    ToolCallCountEventTrigger | PhysicalTimeElapsedEventTrigger,
    Field(discriminator="type"),
]


OrEventTriggerType = Literal["or"]


class OrEventTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: OrEventTriggerType = "or"
    triggers: list[EventTrigger] = Field(min_length=1)


EventTrigger = Annotated[
    PrimitiveEventTrigger | OrEventTrigger,
    Field(discriminator="type"),
]

OrEventTrigger.model_rebuild()


InvokeAgentActionType = Literal["invoke_agent"]
CallMCPToolActionType = Literal["call_mcp_tool"]
EventActionType = InvokeAgentActionType | CallMCPToolActionType


class InvokeAgentAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: InvokeAgentActionType = "invoke_agent"
    action_id: str
    actor_id: str
    timeout_seconds: PositiveInt | None = None
    # If > 0, the coworker runs this many simulated seconds after the event fires (as a completion). 0 runs now.
    delay_seconds: NonNegativeFloat = 0
    # When set, the coworker reaches out on its own: the directive goes into its system prompt for this run.
    directive: str | None = None
    # A fixed-words line's direct call, which a scripted gold plays instead of this turn.
    say_call: CallMCPToolAction | None = None


class CallMCPToolAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: CallMCPToolActionType = "call_mcp_tool"
    action_id: str
    actor_id: str  # TA, VCA, or Coordinator
    tool_name: str
    # If > 0, the call is dispatched this many simulated seconds after the event fires.
    delay_seconds: NonNegativeFloat = 0
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


InvokeAgentAction.model_rebuild()

EventAction = Annotated[
    InvokeAgentAction | CallMCPToolAction,
    Field(discriminator="type"),
]


class EventDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str
    enabled: bool = True
    trigger: EventTrigger
    actions: list[EventAction] = Field(default_factory=list)
    # Written by the compiler; the coordinator does not read it (the action's `actor_id` decides who acts).
    attributed_to: str | None = None
