"""Completions scheduled on the simulated clock: effects (a delayed reply, a durative coworker run) that fire when simulated time reaches their due instant. File-backed and read fresh."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from .events.models import EventAction
from .utils import write_json


class PendingCompletion(BaseModel):
    id: int
    label: str
    fire_at: str  # ISO 8601, in simulated time
    event_id: str | None = None
    # A completion with no action is corrupt; `_fire_due_completions` logs it.
    action: EventAction | None = None
    # Requeues after a skipped same-actor dispatch; bounds the retry for a permanently busy actor.
    requeue_count: int = 0
    # Marks the last try of a coworker turn that failed twice, so its own failure is final.
    backoff_retry: bool = False


class PendingCompletionsState(BaseModel):
    next_id: int = 1
    pending: list[PendingCompletion] = []


class PendingCompletionsStore:
    def __init__(self, checkpoint_observations_dir: Path) -> None:
        self.checkpoint_observations_dir = checkpoint_observations_dir
        if not self.path.exists():
            self._write(PendingCompletionsState())

    @property
    def path(self) -> Path:
        return self.checkpoint_observations_dir / "pending_completions.json"

    def _write(self, state: PendingCompletionsState) -> None:
        write_json(self.path, state.model_dump(mode="json"))

    def read(self) -> PendingCompletionsState:
        if not self.path.exists():
            return PendingCompletionsState()
        return PendingCompletionsState.model_validate_json(self.path.read_text(encoding="utf-8"))

    def add(
        self,
        label: str,
        fire_at: str,
        action: EventAction | None = None,
        event_id: str | None = None,
        requeue_count: int = 0,
        backoff_retry: bool = False,
    ) -> PendingCompletion:
        state = self.read()
        completion = PendingCompletion(
            id=state.next_id,
            label=label,
            fire_at=fire_at,
            action=action,
            event_id=event_id,
            requeue_count=requeue_count,
            backoff_retry=backoff_retry,
        )
        state.next_id += 1
        state.pending.append(completion)
        self._write(state)
        return completion

    def move_earlier(self, completion_id: int, fire_at: str) -> bool:
        """Bring a pending completion forward to `fire_at`; never pushes it later. True if it moved."""
        state = self.read()
        for c in state.pending:
            if c.id == completion_id and datetime.fromisoformat(fire_at) < datetime.fromisoformat(c.fire_at):
                c.fire_at = fire_at
                self._write(state)
                return True
        return False

    def pop_due(self, now: datetime, label_prefix: str = "") -> list[PendingCompletion]:
        """Claim the completions due at ``now`` (matching ``label_prefix``) in one write, sorted by (fire_at, id).

        One read-modify-write lets the caller dispatch them concurrently without a race on the file."""
        state = self.read()
        due, future = [], []
        for c in state.pending:
            is_due = datetime.fromisoformat(c.fire_at) <= now and c.label.startswith(label_prefix)
            (due if is_due else future).append(c)
        if due:
            state.pending = future
            self._write(state)
        due.sort(key=lambda c: (c.fire_at, c.id))
        return due

    def pop_last_tries(self) -> list[PendingCompletion]:
        """Claim every queued last try (`backoff_retry`), due or not, in one write; the run end uses this."""
        state = self.read()
        last = [c for c in state.pending if c.backoff_retry]
        if last:
            state.pending = [c for c in state.pending if not c.backoff_retry]
            self._write(state)
        last.sort(key=lambda c: (c.fire_at, c.id))
        return last

    def next_fire_at(self, now: datetime) -> str | None:
        future = [c for c in self.read().pending if datetime.fromisoformat(c.fire_at) > now]
        if not future:
            return None
        return min(future, key=lambda c: datetime.fromisoformat(c.fire_at)).fire_at
