"""The coordinator's outcome ledger: an append-only, time-ordered record of what happened to each wake and completion.

`deliveries.jsonl` and `pending_completions.json` record intentions; this records results. Wake outcomes:

    spawned             a process really started
    empty_wake_skipped  the cursor drained empty, so nothing was spawned
    actor_locked        the coworker was mid-turn; the turn is requeued, or lost
    requeued / dropped  the requeue backstop fired, or gave up after the maximum attempts
    retried             a turn failed before writing anything and is run again
    dispatch_error      an exception on the dispatch path
    run_ended           the turn came due after the run end was written, so it did not start

The score never reads it and the coordinator never branches on it; run health counts lost turns from
the wake outcomes. Every write is swallowed so telemetry cannot fail a run, and a wake outcome that
could not be written is reported to the run end as a world fault. It holds identifiers, timings and a
bounded error string only, never message bodies, prompts or credentials, because it travels inside the
run snapshot.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import UUID

from pydantic import BaseModel

logger = logging.getLogger(__name__)

# The one free-text field; bounded so the ledger stays readable line by line.
_MAX_ERROR_CHARS = 500


class TimelineEvent(BaseModel):
    """One transition. Fields that do not apply are absent from the serialized line (`exclude_none`)."""

    kind: str  # run_started | clock_advance | completion_scheduled | completion_due
    #          | wake_outcome | vca_spawn | vca_exit | world_fault
    sim_time: str
    wall_time: str  # real UTC; diverges from sim_time
    call_id: UUID | None = None

    completion_id: int | None = None
    label: str | None = None
    fire_at: str | None = None
    actor_id: str | None = None
    event_id: str | None = None
    requeue_count: int | None = None

    outcome: str | None = None  # vocabulary in the module docstring
    requeued_as: int | None = None  # on a `requeued`: the replacement completion's id
    run_id: str | None = None
    attempt: int | None = None  # on a `retried`: which attempt failed
    status: str | None = None  # AgentRunRecord.status, on vca_exit
    pid: int | None = None  # on vca_spawn
    error: str | None = None

    from_time: str | None = None
    to_time: str | None = None
    seconds: float | None = None  # what actually elapsed
    requested_seconds: float | None = None  # differs when the end-of-day horizon clamped the advance
    reason: str | None = None  # the verb that moved the clock (wait | await_next), or the kind of completion queued

    verb: str | None = None  # the time verb that stopped at the cap


class TimelineStore:
    """Append-only timeline.jsonl next to mcp_calls.jsonl and deliveries.jsonl."""

    def __init__(self, checkpoint_observations_dir: Path) -> None:
        self.path = checkpoint_observations_dir / "timeline.jsonl"
        self._lock = Lock()

    def append(self, event: TimelineEvent) -> bool:
        """Append one line; False when it could not be written. Never raises, so telemetry cannot fail the dispatch path."""
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(event.model_dump_json(exclude_none=True) + "\n")
        except Exception as e:  # noqa: BLE001 — never propagate
            logger.warning(f"timeline: could not append {event.kind}: {e!r}")
            return False
        return True

    def read(self) -> list[TimelineEvent]:
        if not self.path.exists():
            return []
        out = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                out.append(TimelineEvent.model_validate_json(line))
            except Exception:  # noqa: BLE001 — a torn last line must not hide the rest
                continue
        return out


def truncate_error(error: object) -> str:
    """The exception string, cut at _MAX_ERROR_CHARS."""
    text = error if isinstance(error, str) else repr(error)
    return text if len(text) <= _MAX_ERROR_CHARS else text[:_MAX_ERROR_CHARS] + "…"


def wall_now() -> str:
    return datetime.now(UTC).isoformat()
