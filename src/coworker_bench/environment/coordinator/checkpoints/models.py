"""Models for checkpoints, their observations and event occurrences."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_serializer

from ..events.models import (
    EventActionType,
    EventDefinition,
    OrEventTriggerType,
    PhysicalTimeElapsedEventTriggerType,
    ToolCallCountEventTriggerType,
)

ToolCallCheckpointType = Literal["tool_call"]
PeriodicCheckpointType = Literal["periodic"]
CheckpointType = ToolCallCheckpointType | PeriodicCheckpointType


class ToolCallCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ToolCallCheckpointType = "tool_call"


class PeriodicCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: PeriodicCheckpointType = "periodic"
    interval_seconds: float = Field(default=1.0, gt=0)


Checkpoint = Annotated[
    ToolCallCheckpoint | PeriodicCheckpoint,
    Field(discriminator="type"),
]


def default_checkpoints() -> list[Checkpoint]:
    return [ToolCallCheckpoint(), PeriodicCheckpoint()]


class ToolCallCheckpointObservation(BaseModel):
    sequence: int
    call_id: UUID | None = None
    actor_id: str  # TA, VCA, or Coordinator
    tool_name: str
    arguments: dict[str, JsonValue]
    result_summary: dict[str, JsonValue] | None = None
    error: str | None = None
    timestamp: str
    sim_time: str | None = None
    event_id: str | None = None
    # True for a target call recorded once its day was over, including the sign_off itself and a wait
    # that reached the end of the day. Such a call can never trigger an event.
    day_over: bool = False

    @model_serializer(mode="wrap")
    def _day_over_only_when_set(self, handler):
        # Omitted unless set, so records of calls inside the day stay as they are.
        data = handler(self)
        if not self.day_over:
            data.pop("day_over", None)
        return data


class PhysicalTimeCheckpointObservation(BaseModel):
    trajectory_started_at: str


class CheckpointObservations(BaseModel):
    tool_calls: list[ToolCallCheckpointObservation] = Field(default_factory=list)
    physical_time: PhysicalTimeCheckpointObservation
    observed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ToolCallCountEventTriggerOccurrence(BaseModel):
    type: ToolCallCountEventTriggerType = "tool_call_count"
    observed_tool_call_count: int
    last_call: ToolCallCheckpointObservation


class PhysicalTimeElapsedEventTriggerOccurrence(BaseModel):
    type: PhysicalTimeElapsedEventTriggerType = "physical_time_elapsed"
    trajectory_started_at: str
    elapsed_seconds: float


PrimitiveEventTriggerOccurrence = Annotated[
    ToolCallCountEventTriggerOccurrence | PhysicalTimeElapsedEventTriggerOccurrence,
    Field(discriminator="type"),
]


class OrEventTriggerOccurrence(BaseModel):
    type: OrEventTriggerType = "or"
    triggers: list[EventTriggerOccurrence]


EventTriggerOccurrence = Annotated[
    PrimitiveEventTriggerOccurrence | OrEventTriggerOccurrence,
    Field(discriminator="type"),
]

OrEventTriggerOccurrence.model_rebuild()


EventOccurrenceStatus = Literal["running", "completed", "failed"]
# The final state of the effect, not of the scheduling: a delayed action is `scheduled` until its
# completion comes due (`runtime._dispatch_completion`), so `scheduled` at snapshot time means the effect
# had not reached the world. `skipped` is a same-instant collision on the coworker's lock (requeued).
ActionDispatchStatus = Literal["scheduled", "completed", "skipped", "failed"]


class ActionDispatch(BaseModel):
    action_id: str
    action_type: EventActionType
    status: ActionDispatchStatus
    started_at: str
    completed_at: str
    output: dict[str, JsonValue] | None = None
    error: str | None = None


class EventOccurrence(BaseModel):
    event: EventDefinition
    status: EventOccurrenceStatus
    occurred_at: str
    checkpoint: CheckpointType
    trigger: EventTriggerOccurrence
    dispatches: list[ActionDispatch] = Field(default_factory=list)
