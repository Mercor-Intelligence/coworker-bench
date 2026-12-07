"""The coworkers' side of the day, read off the coordinator's files once the run has ended.

The agent's transcript holds only what the agent saw. What each coworker did on its wakes (the
message that woke it, what it said, which tools it called, how the turn ended) is in the coordinator
root: `timeline.jsonl` for the wake outcomes, `agent_configs/<actor>/runs/<run>/` for each turn's
record and loop output, `mcp_calls.jsonl` for the calls the gateway recorded. `build_coworker_record`
joins them into one record the reference agent embeds in its ATIF transcript, so a run's coworker
turns travel with the run wherever the transcript is kept. It is read once the final snapshot is
written, when every turn has ended and every file is whole.

Two bounds keep the record a transcript and not an export: each string is cut at STRING_CHARS and
the whole record at RECORD_BYTES (oldest step text goes first, identifiers never). A coworker's
system prompt (its persona, instructions and directives) is left out: the turn's delta starts at the
wake message, as `read_vca_history` reads it.

The `run` block is the world's own account of the day, identifiers and times only: the run end as
recorded, the coworker turns the timeline records as lost (counted as grader/health.py
`lost_turns` counts them, so the two never disagree), and every event occurrence.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .lifecycle import RUN_ENDED
from .runtime import RUN_END_FILENAME
from .state.store import (
    AGENT_OUTPUT_FILENAME,
    INITIAL_MESSAGES_FILENAME,
    RUN_RECORD_FILENAME,
    CoordinatorStore,
)

SCHEMA = "coworker-record/1"
STRING_CHARS = 4000
RECORD_BYTES = 2 * 1024 * 1024
ELLIPSIS = "…"


def build_coworker_record(store: CoordinatorStore) -> dict[str, Any]:
    """One entry per coworker wake, oldest first, bounded to RECORD_BYTES."""
    actors = _actor_ids(store)
    timeline = _timeline(store)
    turns: list[dict[str, Any]] = []
    for actor_id in actors:
        for run_dir in _run_dirs(store, actor_id):
            turn = _turn(actor_id, run_dir, timeline.get(run_dir.name, {}))
            if turn is not None:
                turns.append(turn)
    turns.extend(_lost_wakes(timeline, {t["run_id"] for t in turns}))
    turns.sort(key=lambda t: (t.get("started_at") or t.get("wall_time") or "", t.get("run_id") or ""))
    unattributed = _attach_calls(store, turns, _last_wall_time(store))
    record = {
        "schema": SCHEMA,
        "actors": sorted(actors),
        "turns": turns,
        "unattributed_calls": unattributed,
        "run": _run_block(store),
        "truncated": False,
    }
    return _bound(record)


def _last_wall_time(store: CoordinatorStore) -> str | None:
    """The last moment the timeline recorded, in wall time. The run end itself is written on the
    simulated clock (run_end.json `at`), which is no bound on a wall-clock call timestamp."""
    walls = [e.wall_time for e in store.observations.timeline.read() if e.wall_time]
    return max(walls) if walls else None


def _run_block(store: CoordinatorStore) -> dict[str, Any]:
    end = _read_json(store.root / RUN_END_FILENAME)
    end = end if isinstance(end, dict) else None
    wakes = [e.model_dump(exclude_none=True) for e in store.observations.timeline.read() if e.kind == "wake_outcome"]
    return {
        "end": None
        if end is None
        else {
            "reason": end.get("reason"),
            "at": end.get("at"),
            "world_faults": [_cut(f) for f in end.get("world_faults") or []],
            "gold_world": "gold_world" in end,
        },
        "lost_turns": _lost_turns(wakes),
        "events": _events(store, end.get("at") if end else None),
    }


def _lost_turns(wakes: list[dict[str, Any]]) -> dict[str, int]:
    """The same count as grader/health.py `lost_turns`, over the timeline's wake outcomes."""
    outcomes: dict[str, int] = {}
    for ev in wakes:
        if ev.get("outcome"):
            outcomes[ev["outcome"]] = outcomes.get(ev["outcome"], 0) + 1
    lost = {k: outcomes[k] for k in ("dispatch_error", "dropped_requeue_exhausted") if outcomes.get(k)}
    answered = outcomes.get("requeued", 0) + outcomes.get("dropped_requeue_exhausted", 0)
    if (unanswered := outcomes.get("actor_locked", 0) - answered) > 0:
        lost["actor_locked"] = unanswered
    requeued_as = {ev.get("completion_id"): ev.get("requeued_as") for ev in wakes if ev.get("outcome") == "requeued"}
    ended = {
        ev.get("completion_id")
        for ev in wakes
        if ev.get("outcome") in ("retry_settled", "dropped_requeue_exhausted", "dispatch_error", RUN_ENDED)
    }

    def ended_somehow(completion_id: Any) -> bool:
        seen: set[Any] = set()
        while completion_id in requeued_as and completion_id not in seen:
            seen.add(completion_id)
            completion_id = requeued_as[completion_id]
        return completion_id in ended

    if retries := sum(
        1 for ev in wakes if ev.get("outcome") == "retry_after_backoff" and not ended_somehow(ev.get("requeued_as"))
    ):
        lost["retry_never_ran"] = retries
    return lost


def _events(store: CoordinatorStore, run_end_at: str | None) -> list[dict[str, Any]]:
    out = []
    for event_id in sorted(store.event_occurrences.event_ids()):
        try:
            occurrence = store.event_occurrences.read(event_id)
        except Exception:  # noqa: BLE001 - a torn occurrence file loses one row, not the record
            continue
        if occurrence is None:
            continue
        out.append(
            {
                "event_id": event_id,
                "status": occurrence.status,
                "occurred_at": occurrence.occurred_at,
                "checkpoint": occurrence.checkpoint,
                "after_run_end": run_end_at is not None and occurrence.occurred_at > run_end_at,
                "dispatches": [
                    {
                        "action_id": d.action_id,
                        "action_type": d.action_type,
                        "status": d.status,
                        "started_at": d.started_at,
                        "completed_at": d.completed_at,
                        "error": _cut(d.error),
                    }
                    for d in occurrence.dispatches
                ],
            }
        )
    out.sort(key=lambda e: (e["occurred_at"], e["event_id"]))
    return out


def _actor_ids(store: CoordinatorStore) -> set[str]:
    ids: set[str] = set()
    try:
        ids.update(store.config.read().agents)
    except Exception:  # noqa: BLE001 - a world with no config still has its run directories
        pass
    root = store.agent_configs_dir
    if root.is_dir():
        ids.update(p.name for p in root.iterdir() if (p / "runs").is_dir())
    return ids


def _run_dirs(store: CoordinatorStore, actor_id: str) -> list[Path]:
    runs = store.agent_configs_dir / actor_id / "runs"
    if not runs.is_dir():
        return []
    return [p for p in runs.iterdir() if p.is_dir()]


def _timeline(store: CoordinatorStore) -> dict[str, dict[str, Any]]:
    """Timeline lines keyed by run id; lost wakes (no run id) under their completion id."""
    by_run: dict[str, dict[str, Any]] = {}
    for event in store.observations.timeline.read():
        key = event.run_id or (f"completion:{event.completion_id}" if event.completion_id is not None else None)
        if key is None:
            continue
        entry = by_run.setdefault(key, {"kinds": []})
        entry["kinds"].append(event.kind)
        if event.kind == "vca_spawn":
            entry["spawned_sim"] = event.sim_time
            entry["spawned_wall"] = event.wall_time
            entry["pid"] = event.pid
        elif event.kind == "vca_exit":
            entry["exit_sim"] = event.sim_time
            entry["exit_wall"] = event.wall_time
            entry["outcome"] = event.outcome
            entry["exit_status"] = event.status
            entry["exit_error"] = event.error
            entry["event_id"] = event.event_id
            entry["completion_id"] = event.completion_id
        elif event.kind == "wake_outcome":
            entry.setdefault("outcome", event.outcome)
            entry["actor_id"] = event.actor_id
            entry["event_id"] = event.event_id
            entry["completion_id"] = event.completion_id
            entry["label"] = event.label
            entry["wall_time"] = event.wall_time
            entry["sim_time"] = event.sim_time
            entry["error"] = event.error
    return by_run


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _turn(actor_id: str, run_dir: Path, timeline: dict[str, Any]) -> dict[str, Any] | None:
    record = _read_json(run_dir / RUN_RECORD_FILENAME)
    if not isinstance(record, dict):
        return None
    seed = _read_json(run_dir / INITIAL_MESSAGES_FILENAME)
    output = _read_json(run_dir / AGENT_OUTPUT_FILENAME)
    messages = output.get("messages") if isinstance(output, dict) else None
    steps: list[dict[str, Any]] = []
    if isinstance(messages, list):
        # The delta past the seed starts at the wake message; the seed's system prompt is never in it.
        start = max(0, len(seed) - 1) if isinstance(seed, list) else 0
        steps = [s for s in (_step(m) for m in messages[start:]) if s is not None]
    usage = output.get("usage") if isinstance(output, dict) else None
    return {
        "actor_id": actor_id,
        "run_id": run_dir.name,
        "status": record.get("status"),
        "error": _cut(record.get("error")),
        "in_history": record.get("in_history", True),
        "started_at": record.get("started_at"),
        "completed_at": record.get("completed_at"),
        "spawned_sim": timeline.get("spawned_sim"),
        "exit_sim": timeline.get("exit_sim"),
        "outcome": timeline.get("outcome"),
        "event_id": timeline.get("event_id"),
        "completion_id": timeline.get("completion_id"),
        "usage": _usage(usage),
        "steps": steps,
        "calls": [],
    }


def _lost_wakes(timeline: dict[str, dict[str, Any]], spawned: set[str]) -> list[dict[str, Any]]:
    """Wakes the timeline recorded with no run directory: a turn that was lost, skipped or dropped."""
    out = []
    for key, entry in timeline.items():
        if key in spawned or "vca_spawn" in entry["kinds"] or "wake_outcome" not in entry["kinds"]:
            continue
        out.append(
            {
                "actor_id": entry.get("actor_id"),
                "run_id": None,
                "status": None,
                "error": _cut(entry.get("error")),
                "in_history": False,
                "started_at": None,
                "completed_at": None,
                "wall_time": entry.get("wall_time"),
                "sim_time": entry.get("sim_time"),
                "outcome": entry.get("outcome"),
                "event_id": entry.get("event_id"),
                "completion_id": entry.get("completion_id"),
                "label": entry.get("label"),
                "usage": None,
                "steps": [],
                "calls": [],
            }
        )
    return out


def _step(message: Any) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return None
    role = message.get("role")
    if role == "system":
        return None
    step: dict[str, Any] = {"role": role, "text": _cut(_text(message.get("content")))}
    if role == "assistant":
        calls = []
        for call in message.get("tool_calls") or []:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict):
                continue
            calls.append(
                {
                    "id": call.get("id"),
                    "name": function.get("name"),
                    "arguments": _cut(_arguments(function.get("arguments"))),
                }
            )
        if calls:
            step["tool_calls"] = calls
        if message.get("reasoning_content"):
            step["reasoning"] = _cut(_text(message.get("reasoning_content")))
    elif role == "tool":
        step["tool_call_id"] = message.get("tool_call_id")
    return step


def _arguments(raw: Any) -> str:
    if isinstance(raw, str):
        return raw
    try:
        return json.dumps(raw, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(raw)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
    return "" if content is None else str(content)


def _usage(usage: Any) -> dict[str, Any] | None:
    if not isinstance(usage, dict):
        return None
    keys = ("prompt_tokens", "completion_tokens", "cached_tokens", "reasoning_tokens", "cost_usd")
    kept = {k: usage[k] for k in keys if isinstance(usage.get(k), (int, float))}
    return kept or None


def _attach_calls(
    store: CoordinatorStore, turns: list[dict[str, Any]], run_end_wall: str | None
) -> list[dict[str, Any]]:
    """Each turn gets the gateway's record of its calls: a tool that errored shows here, not in
    the loop output, which only keeps what the model was told. A turn's window closes at the
    earliest of its completed_at, the same actor's next turn, and the run's last recorded moment,
    so a turn whose process died with run.json still `running` cannot take the actor's later calls.
    Calls in no window come back, for the record's `unattributed_calls`."""
    starts: dict[str, list[str]] = {}
    for t in turns:
        if t.get("run_id") and t.get("started_at"):
            starts.setdefault(t["actor_id"], []).append(t["started_at"])
    windows = []
    for t in turns:
        if not (t.get("run_id") and t.get("started_at")):
            continue
        later = [s for s in starts[t["actor_id"]] if s > t["started_at"]]
        ends = [e for e in (t.get("completed_at"), min(later) if later else None, run_end_wall) if e]
        windows.append((t["actor_id"], t["started_at"], min(ends) if ends else "\uffff", t))
    try:
        calls = store.observations.tool_calls.read()
    except Exception:  # noqa: BLE001 - a torn calls file loses the calls column, not the record
        return []
    unattributed = []
    for call in calls:
        row = {
            "sequence": call.sequence,
            "tool": call.tool_name,
            "sim_time": call.sim_time,
            "error": _cut(call.error),
            "event_id": call.event_id,
        }
        for actor_id, start, end, turn in windows:
            if call.actor_id == actor_id and start <= call.timestamp <= end:
                turn["calls"].append(row)
                break
        else:
            if call.actor_id in starts:
                unattributed.append({**row, "actor_id": call.actor_id, "timestamp": call.timestamp})
    return unattributed


def _cut(value: Any) -> Any:
    if isinstance(value, str) and len(value) > STRING_CHARS:
        return value[:STRING_CHARS] + ELLIPSIS
    return value


def _size(record: dict[str, Any]) -> int:
    return len(json.dumps(record, ensure_ascii=False).encode("utf-8"))


def _bound(record: dict[str, Any]) -> dict[str, Any]:
    """Shrink to RECORD_BYTES: first the oldest step texts, then the oldest steps, never an id."""
    if _size(record) <= RECORD_BYTES:
        return record
    record["truncated"] = True
    for turn in record["turns"]:
        for step in turn["steps"]:
            for key in ("text", "reasoning"):
                if step.get(key):
                    step[key] = ELLIPSIS
            for call in step.get("tool_calls") or []:
                call["arguments"] = ELLIPSIS
        if _size(record) <= RECORD_BYTES:
            return record
    for turn in record["turns"]:
        turn["steps"] = []
        turn["calls"] = []
        if _size(record) <= RECORD_BYTES:
            return record
    record["unattributed_calls"] = []
    return record
