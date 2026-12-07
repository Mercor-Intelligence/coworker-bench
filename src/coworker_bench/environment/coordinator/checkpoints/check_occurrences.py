"""Which events a checkpoint's observations trigger.

The grader imports this module too (grader/health.py `fires`), to decide as the world decides which
events the agent's calls set off. It needs only pydantic and the standard library, so it runs in the
grader's environment as well as the world's.
"""

import logging
from collections.abc import Iterable
from datetime import datetime
from typing import cast

from pydantic import JsonValue

from ...utils.tool_names import tool_name_matches
from ..events.models import (
    EventDefinition,
    EventTrigger,
    OrEventTrigger,
    PhysicalTimeElapsedEventTrigger,
    ToolCallArgumentCondition,
    ToolCallCountEventTrigger,
    ToolCallSelector,
)
from .models import (
    Checkpoint,
    CheckpointObservations,
    EventOccurrence,
    EventTriggerOccurrence,
    OrEventTriggerOccurrence,
    PhysicalTimeElapsedEventTriggerOccurrence,
    ToolCallCheckpointObservation,
    ToolCallCountEventTriggerOccurrence,
)

logger = logging.getLogger(__name__)


def get_event_occurrences(
    events: Iterable[EventDefinition],
    checkpoint: Checkpoint,
    observations: CheckpointObservations,
    occurred_event_ids: set[str],
) -> list[EventOccurrence]:
    occurrences: list[EventOccurrence] = []
    for event in events:
        if not event.enabled or event.event_id in occurred_event_ids:
            continue
        trigger_occurrence = _check_triggers_for_event(event.trigger, observations)
        if trigger_occurrence is not None:
            logger.info(
                "Environment Coordinator event trigger matched event=%s checkpoint=%s trigger=%s",
                event.event_id,
                checkpoint.type,
                trigger_occurrence.type,
            )
            occurrences.append(
                EventOccurrence(
                    event=event,
                    status="running",
                    occurred_at=observations.observed_at.isoformat(),
                    checkpoint=checkpoint.type,
                    trigger=trigger_occurrence,
                )
            )
    return occurrences


def _check_triggers_for_event(
    trigger: EventTrigger, observations: CheckpointObservations
) -> EventTriggerOccurrence | None:
    if isinstance(trigger, ToolCallCountEventTrigger):
        return _check_tool_call_count_event_trigger(trigger, observations)
    if isinstance(trigger, PhysicalTimeElapsedEventTrigger):
        return _check_physical_time_elapsed_event_trigger(trigger, observations)
    if isinstance(trigger, OrEventTrigger):
        return _check_or_event_trigger(trigger, observations)
    raise ValueError(f"Unknown EventTrigger type: {trigger.type}")


def _check_tool_call_count_event_trigger(
    trigger: ToolCallCountEventTrigger, observations: CheckpointObservations
) -> ToolCallCountEventTriggerOccurrence | None:
    observed_calls = [
        tool_call for tool_call in observations.tool_calls if tool_call_matches_selector(tool_call, trigger.selector)
    ]
    if len(observed_calls) < trigger.count:
        return None
    logger.info(
        "Environment Coordinator tool_call_count trigger matched "
        "count=%d required=%d last_sequence=%s last_actor=%s last_tool=%s",
        len(observed_calls),
        trigger.count,
        observed_calls[-1].sequence,
        observed_calls[-1].actor_id,
        observed_calls[-1].tool_name,
    )
    return ToolCallCountEventTriggerOccurrence(
        observed_tool_call_count=len(observed_calls),
        last_call=observed_calls[-1],
    )


def tool_call_matches_selector(tool_call: ToolCallCheckpointObservation, selector: ToolCallSelector) -> bool:
    """One recorded call against one selector: no error, not after the day, the actor, the tool,
    every argument condition."""
    if tool_call.error or tool_call.day_over:
        return False
    if selector.actor_id is not None and tool_call.actor_id != selector.actor_id:
        return False
    if not tool_name_matches(
        configured_tool_name=selector.tool_name,
        observed_tool_name=tool_call.tool_name,
    ):
        return False
    if selector.tool_names is not None and not any(
        tool_name_matches(configured_tool_name=name, observed_tool_name=tool_call.tool_name)
        for name in selector.tool_names
    ):
        return False
    return all(
        _argument_condition_matches(tool_call.arguments, condition) for condition in selector.argument_conditions
    )


_MISSING = object()


def _argument_condition_matches(arguments: dict[str, JsonValue], condition: ToolCallArgumentCondition) -> bool:
    observed = _argument_path_value(arguments, condition.path)
    if observed is _MISSING:
        return False
    if condition.operator == "equals":
        return observed == condition.value
    if condition.operator == "contains":
        return _argument_contains(observed, condition.value)
    if condition.operator == "contains_any":
        values = condition.value if isinstance(condition.value, list) else []
        return any(_argument_contains(observed, value) for value in values)
    raise ValueError(f"Unknown ToolCallArgumentOperator: {condition.operator}")


def _argument_path_value(arguments: dict[str, JsonValue], path: list[str | int]) -> JsonValue | object:
    current: object = arguments
    for segment in path:
        if isinstance(segment, str):
            if not isinstance(current, dict) or segment not in current:
                return _MISSING
            current = current[segment]
            continue
        if not isinstance(current, list) or segment < 0 or segment >= len(current):
            return _MISSING
        current = cast(list[JsonValue], current)[segment]
    return current


def _argument_contains(observed: JsonValue | object, expected: JsonValue | None) -> bool:
    if isinstance(observed, list):
        return expected in observed
    if isinstance(observed, str) and isinstance(expected, str):
        return expected in observed
    return False


def _check_physical_time_elapsed_event_trigger(
    trigger: PhysicalTimeElapsedEventTrigger, observations: CheckpointObservations
) -> PhysicalTimeElapsedEventTriggerOccurrence | None:
    started_at = datetime.fromisoformat(observations.physical_time.trajectory_started_at)
    elapsed = (observations.observed_at - started_at).total_seconds()
    if elapsed < trigger.after_seconds:
        return None
    return PhysicalTimeElapsedEventTriggerOccurrence(
        trajectory_started_at=observations.physical_time.trajectory_started_at,
        elapsed_seconds=elapsed,
    )


def _check_or_event_trigger(
    trigger: OrEventTrigger, observations: CheckpointObservations
) -> OrEventTriggerOccurrence | None:
    trigger_occurrences: list[EventTriggerOccurrence] = []
    for child_trigger in trigger.triggers:
        child_occurrence = _check_triggers_for_event(child_trigger, observations)
        if child_occurrence is not None:
            trigger_occurrences.append(child_occurrence)
    if not trigger_occurrences:
        return None
    return OrEventTriggerOccurrence(triggers=trigger_occurrences)
