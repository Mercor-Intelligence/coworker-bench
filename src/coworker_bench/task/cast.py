"""Who says what in a task's world, read once for the compiler, the validators and the grader."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from coworker_bench.task.model import Actor, Task
from coworker_bench.task.tool_vocabulary import CHAT_TOOL_PREFIX


@dataclass(frozen=True)
class Line:
    """A line with fixed words: a world event, or a coworker move with `say`.

    `attributed_to` is the coworker who says it; None for a world event, which posts under its `source`."""

    id: str
    source: str
    trigger: Any
    content: str | None
    surface: str | None
    action: Any
    attributed_to: str | None
    delay_seconds: int = 0

    @property
    def acts_in_chat(self) -> bool:
        """True when the line does anything in chat: a post, a reply, a reaction, a rename or a delete."""
        return self.action is None or self.action.tool.startswith(CHAT_TOOL_PREFIX)


@dataclass(frozen=True)
class DirectedMove:
    """A coworker move with a `directive`: the coworker writes its own words. `index` is 1-based."""

    index: int
    id: str
    trigger: Any
    delay_seconds: int
    directive: str


def scripted_lines(task: Task) -> list[Line]:
    """Every line with fixed words: the world's events, then each coworker's `say` moves."""
    lines = [Line(e.id, e.source, e.trigger, e.content, e.surface, e.action, None) for e in task.environment.events]
    for actor in task.actors:
        for move in actor.vca.moves if actor.vca else []:
            if move.say is not None:
                lines.append(
                    Line(
                        move.id,
                        actor.name,
                        move.trigger,
                        move.say.content,
                        move.say.surface,
                        move.say.action,
                        actor.id,
                        move.delaySeconds,
                    )
                )
    return lines


def chat_senders(task: Task) -> dict[str, str]:
    """A world event's `source` → the minted id it acts as in chat."""
    from coworker_bench.task.identity import event_chat_senders

    return event_chat_senders([line for line in scripted_lines(task) if line.attributed_to is None], keep_bare=False)


def unplayed_addresses(task: Task) -> list[str]:
    """The addresses of the people the world names but never plays."""
    return [a.address for a in task.actors if a.vca is None and a.address]


def directed_moves(actor: Actor) -> list[DirectedMove]:
    """A coworker's moves that it words itself, numbered among all its moves."""
    return [
        DirectedMove(i, move.id, move.trigger, move.delaySeconds, move.directive)
        for i, move in enumerate(actor.vca.moves if actor.vca else [], start=1)
        if move.directive is not None
    ]


def watchers(task: Task) -> dict[str, list[str]]:
    """Chat channel id → the coworkers who watch it."""
    out: dict[str, list[str]] = {}
    for actor in task.played:
        for space_id, setting in actor.vca.spaces.items():
            if setting == "watching":
                out.setdefault(space_id, []).append(actor.id)
    return out


def muted(task: Task) -> dict[str, list[str]]:
    """Space id → the coworkers a delivery there does not wake."""
    out: dict[str, list[str]] = {}
    for actor in task.played:
        for space_id, setting in actor.vca.spaces.items():
            if setting == "muted":
                out.setdefault(space_id, []).append(actor.id)
    return out


def away(task: Task) -> list[str]:
    """The coworkers no delivery wakes."""
    return sorted(a.id for a in task.played if a.vca.away)


def away_windows(task: Task) -> dict[str, list[list[str]]]:
    """Each coworker with away windows → its `[from, until]` spans, in time order."""
    return {a.id: [[w.from_, w.until] for w in a.vca.awayWindows] for a in task.played if a.vca.awayWindows}
