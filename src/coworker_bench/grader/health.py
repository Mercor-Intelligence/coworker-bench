"""Did the world work? Run health, and the events the agent's own sign-off cut off.

Input: the task file and the `Run`. Output: a `RunHealth` whose verdict is `OK` (the world ran as the
task wrote it), `VOID` (an event never fired, a coworker turn was lost, the run crashed, the world
recorded a fault, or an agent other than the scripted gold driver played in the gold world) or
`unknown` (a record needed to tell was missing or damaged). VOID and unknown describe the world, so
`score.py` gives neither a score.

`agent_ended` finds the events that never reached the world because the agent signed off first; those
are the agent's doing. The coworker-rules judge runs by default (`CB_RUN_HEALTH_COWORKERS=0` turns it
off). It can only add warnings, so a judge that fails leaves the verdict standing on the records.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, ValidationInfo, field_validator, model_validator

from coworker_bench.compiler.coordinator import coord_trigger
from coworker_bench.compiler.mail_directory import distribution_lists
from coworker_bench.environment.coordinator.checkpoints.check_occurrences import tool_call_matches_selector
from coworker_bench.environment.coordinator.checkpoints.models import ToolCallCheckpointObservation
from coworker_bench.environment.coordinator.events.models import ToolCallSelector
from coworker_bench.environment.coordinator.lifecycle import RUN_ENDED
from coworker_bench.grader import claude_code
from coworker_bench.grader.run import Run, _args
from coworker_bench.task import cast
from coworker_bench.task.identity import TA_ID
from coworker_bench.task.loader import strip_annotations
from coworker_bench.task.model import Check, Task, Trigger
from coworker_bench.task.run_bundle import RUN_END_PATH
from coworker_bench.task.time_model import sim_instant
from coworker_bench.task.tool_catalog import tool_app
from coworker_bench.task.tool_vocabulary import COMM_WRITE_RE

COWORKERS_SWITCH = "CB_RUN_HEALTH_COWORKERS"
COWORKERS_OFF = frozenset({"0", "false", "no", "off"})


class EventFinding(BaseModel):
    """One declared event or move that came due or was triggered, read off the coordinator's record.

    `ok` is None when the record cannot say: the event was timed, and when the agent left is unknown."""

    event_id: str
    ok: bool | None
    status: str
    detail: str = ""


class RuleEntry(BaseModel):
    """One coworker turn judged against one of that coworker's `vca.rules`."""

    actor: str
    turn: int
    moveId: str | None = None
    seq: list[int] = Field(default_factory=list)
    rule: str
    verdict: Literal["followed", "broke", "n/a"]
    detail: str = ""
    material: bool | None = None
    materialWhy: str = ""
    checkId: str = ""
    agentSeq: int | None = None


class TurnEntry(BaseModel):
    """Whether one coworker turn went beyond its brief without breaking a rule; recorded, not counted."""

    actor: str
    turn: int
    moveId: str | None = None
    wokenBy: str | None = None
    seq: list[int] = Field(default_factory=list)
    offScript: bool
    detail: str = ""


class CoworkerGrid(BaseModel):
    rules: list[RuleEntry] = Field(default_factory=list)
    turns: list[TurnEntry] = Field(default_factory=list)
    cost_usd: float | None = None


class RunHealth(BaseModel):
    """Whether the world ran as written. `reasons` make it VOID; `unknown` lists what could not be read."""

    verdict: Literal["OK", "VOID", "unknown"]
    reasons: list[str] = Field(default_factory=list)
    unknown: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    events: list[EventFinding] = Field(default_factory=list)
    lost_turns: dict[str, int] | None = None
    coworkers: list[RuleEntry] | None = None
    coworker_turns: list[TurnEntry] | None = None
    coworkers_cost_usd: float | None = None
    coworkerConsequential: list[RuleEntry] = Field(default_factory=list)
    # Set when the coworker-rules judge ran and failed; the verdict does not wait on it.
    coworkers_unknown: str | None = None


def check(manifest: dict, run: Run, coworkers: Callable[[Task], CoworkerGrid] | None = None) -> RunHealth:
    """`assess` over a task file. If the check itself fails, the run's health is unknown, never OK."""
    try:
        return assess(Task.model_validate(strip_annotations(manifest)), run, coworkers)
    except Exception as exc:  # noqa: BLE001 - a failed check proves nothing about the run either way
        return RunHealth(verdict="unknown", unknown=[f"run health could not run: {type(exc).__name__}: {exc}"])


def assess(task: Task, run: Run, coworkers: Callable[[Task], CoworkerGrid] | None = None) -> RunHealth:
    """One run's health; `coworkers` is the coworker-rules judge, None while it is switched off.

    Every check runs even when an earlier one cannot, so a VOID run stays VOID when another record is missing."""
    reasons: list[str] = []
    unknown: list[str] = []
    end, end_problem = _run_end(run)
    if end_problem == "missing":
        reasons.append("run end: the coordinator recorded none")
    elif end_problem:
        unknown.append(f"run end: {end_problem}")
    elif end.get("reason") in ("crash", "outage"):
        reasons.append(f"run end: {end['reason']}")
    reasons += [f"world fault: {fault}" for fault in (end or {}).get("world_faults") or []]
    if reason := gold_world_problem(end):
        reasons.append(reason)
    left = agent_left(run, end)

    events = event_findings(task, run, left)
    reasons += [f"event {e.event_id}: {e.status} ({e.detail})" for e in events if e.ok is False]
    unknown += [f"event {e.event_id}: {e.detail}" for e in events if e.ok is None]

    lost = lost_turns(run)
    if lost is None:
        unknown.append("coworker turns: the snapshot has no coordinator timeline, so lost turns cannot be counted")
    reasons += [f"coworker turns lost: {k}={v}" for k, v in sorted((lost or {}).items())]

    grid, cost, rules_unknown = None, None, None
    if coworkers is not None:
        try:
            grid = coworkers(task)
            cost = grid.cost_usd
        except Exception as exc:  # noqa: BLE001 - a judge that fails leaves the rules unread, not followed
            rules_unknown = f"{type(exc).__name__}: {exc}"
            cost = getattr(exc, "cost_usd", None)
    names = {a.id: a.name for a in task.actors}
    broken = [r for r in (grid.rules if grid else []) if r.verdict == "broke"]
    consequential = [r for r in broken if r.material]
    warnings = [f"event {e.event_id}: {e.status} ({e.detail})" for e in events if e.status == "not-sent"]
    warnings += [
        f"Coworker broke a rule. Could affect the grade: {r.checkId}, agent step #{r.agentSeq} ({_broke(r, names)})"
        for r in consequential
    ]
    warnings += [f"{_broke(r, names)} (not consequential: {r.materialWhy})" for r in broken if not r.material]
    warnings += wake_ceiling_warnings(run)
    if rules_unknown:
        warnings.append(f"coworker rules not checked, the judge failed ({rules_unknown})")
    return RunHealth(
        verdict="VOID" if reasons else "unknown" if unknown else "OK",
        reasons=reasons,
        unknown=unknown,
        warnings=warnings,
        events=events,
        lost_turns=lost,
        coworkers=grid and grid.rules,
        coworker_turns=grid and grid.turns,
        coworkers_cost_usd=cost,
        coworkerConsequential=consequential,
        coworkers_unknown=rules_unknown,
    )


def gold_world_problem(end: Mapping[str, Any] | None) -> str | None:
    """Why a run in the gold world measures nothing, or None.

    The gold world (CB_WORLD_GOLD) replays the gold run's lines, so any agent other than the scripted
    driver in the target seat played against a script written for the answer."""
    gold = (end or {}).get("gold_world")
    if gold is None:
        return None
    if not isinstance(gold, dict) or gold.get("unscripted_target") is not False:
        harnesses = gold.get("target_harnesses") if isinstance(gold, dict) else None
        return (
            f"gold world: an agent other than the scripted gold driver played in the world booted "
            f"for the oracle (CB_WORLD_GOLD; target harnesses: {harnesses or 'none recorded'})"
        )
    return None


def _run_end(run: Run) -> tuple[dict | None, str | None]:
    """The coordinator's run-end record, or why it cannot be used: (record, None) or (None, problem)."""
    raw = run.files.get(RUN_END_PATH)
    if raw is None:
        return None, "missing"
    try:
        end = json.loads(raw)
    except ValueError:
        return None, "damaged: not JSON"
    return (end, None) if isinstance(end, dict) and end else (None, f"damaged: {type(end).__name__} {end!r}")


def agent_left(run: Run, end: Mapping[str, Any] | None) -> datetime | None:
    """When the agent left: its sign-off, else the time the coordinator recorded the run's end."""
    return sim_instant(run.signed_off_at()) or sim_instant((end or {}).get("at"))


def _words(content: str | None, action: Any) -> str | None:
    if content:
        return content
    args = action.args if action is not None else {}
    inner = args.get("input") or args.get("request") or {}
    return next((inner[k] for k in ("body", "message", "text") if isinstance(inner.get(k), str)), None)


def _norm(text: str) -> str:
    return " ".join(text.split())


def _pin(tool: str | None, request: Mapping[str, Any]) -> str | None:
    """The thread id a chat post starts its thread under, when it names one: later lines answer it by that id."""
    topic = request.get("topic_id") if tool == "chat_server_post_message" else None
    return topic.strip() if isinstance(topic, str) and topic.strip() else None


def _declared(task: Task) -> list[tuple[str, Any, str | None, str | None, str | None, bool]]:
    """(id, trigger, speaker, fixed words, thread pin, directive) for every world event, say line and
    directive move compile emits."""
    out = []
    for line in cast.scripted_lines(task):
        words = _words(line.content, line.action) if line.attributed_to else None
        args = line.action.args if line.action is not None else {}
        pin = _pin(line.action.tool, args.get("request", args)) if words and line.action is not None else None
        out.append((line.id, line.trigger, line.attributed_to, words, pin, False))
    for actor in task.played:
        if actor.vca is not None:
            out += [(m.id, m.trigger, actor.id, None, None, True) for m in cast.directed_moves(actor)]
    return out


def event_findings(task: Task, run: Run, left: datetime | None) -> list[EventFinding]:
    """Every event or move due before the agent left, or triggered by its calls, against its occurrence.

    `left` is None when the snapshot cannot say when the agent left; a timed event is then `ok=None`."""
    calls = run.all_calls()
    ta_calls = [c for c in calls if c.get("actor_id") == TA_ID]
    occurrences = run.event_occurrences() or {}
    move_of = {c.get("sequence"): c["event_id"] for c in calls if c.get("event_id")}
    pin_of = {c.get("sequence"): _pin(c.get("tool_name"), _args(c)[1]) for c in calls if c.get("event_id")}
    said: defaultdict[str, list[tuple[str, str, str | None]]] = defaultdict(list)
    for m in run.messages():
        if m.seq in move_of:
            said[move_of[m.seq]].append((m.actor, _norm(m.body), pin_of.get(m.seq)))

    def after_left(when: Any) -> bool | None:
        """Whether `when` falls after the agent left; None when that is unknown. A time that cannot be
        read is never after, so it is checked like one that was due."""
        if left is None:
            return None
        at = sim_instant(when)
        return at is not None and at > left

    unknown_end = "when the agent left is unknown, so whether this was due cannot be told"
    lists = distribution_lists(task)
    out = []
    for event_id, trigger, speaker, words, pin, directive in _declared(task):
        occ = occurrences.get(event_id)
        if occ is None:
            if not trigger.at:
                if fires(coord_trigger(trigger, None, lists).model_dump(exclude_unset=True), ta_calls):
                    out.append(
                        EventFinding(
                            event_id=event_id,
                            ok=False,
                            status="missing",
                            detail="triggered, and the coordinator recorded no occurrence",
                        )
                    )
            elif (later := after_left(trigger.at)) is None:
                out.append(EventFinding(event_id=event_id, ok=None, status="unknown", detail=unknown_end))
            elif not later:
                out.append(
                    EventFinding(
                        event_id=event_id,
                        ok=False,
                        status="missing",
                        detail="due, and the coordinator recorded no occurrence",
                    )
                )
            continue
        pending = [d for d in occ.get("dispatches") or [] if d.get("status") != "completed"]
        # The world starts no new turn once the run end is written, so a turn cut off then is the agent's leaving.
        cut_off = [d for d in pending if _not_started_at_run_end(d)]
        pending = [d for d in pending if not _not_started_at_run_end(d)]
        delayed = (
            [after_left((d.get("output") or {}).get("scheduled_for")) for d in pending]
            if pending and all(d.get("status") == "scheduled" for d in pending)
            else []
        )
        if after_left(occ.get("occurred_at")):
            # An action in flight at a step cap or timeout: not held against the world or the agent.
            out.append(
                EventFinding(
                    event_id=event_id,
                    ok=True,
                    status="agent-left",
                    detail=f"fired at {occ.get('occurred_at')}, after the agent left",
                )
            )
        elif occ.get("status") != "completed":
            out.append(
                EventFinding(
                    event_id=event_id,
                    ok=False,
                    status=str(occ.get("status")),
                    detail=f"occurrence recorded at {occ.get('occurred_at')}",
                )
            )
        elif cut_off and (not pending or (delayed and all(delayed))):
            out.append(
                EventFinding(
                    event_id=event_id,
                    ok=True,
                    status="agent-left",
                    detail="the run ended before its coworker turn started",
                )
            )
        elif delayed and all(delayed):
            out.append(
                EventFinding(
                    event_id=event_id,
                    ok=True,
                    status="agent-left",
                    detail="the agent left before its delayed effect was due",
                )
            )
        elif delayed and None in delayed and False not in delayed:
            out.append(EventFinding(event_id=event_id, ok=None, status="unknown", detail=unknown_end))
        elif pending:
            out.append(
                EventFinding(
                    event_id=event_id,
                    ok=False,
                    status=str(pending[0].get("status")),
                    detail=str(pending[0].get("error") or "the effect did not reach the world"),
                )
            )
        elif words and (speaker, _norm(words), pin) not in said[event_id]:
            thread = f" in a new thread under {pin!r}" if pin else ""
            out.append(
                EventFinding(
                    event_id=event_id,
                    ok=False,
                    status="not-said",
                    detail=f"no message tagged with this move is {speaker}'s fixed words{thread}",
                )
            )
        elif directive and all(actor != speaker for actor, _, _ in said[event_id]):
            out.append(
                EventFinding(
                    event_id=event_id, ok=True, status="not-sent", detail=f"{speaker}'s turn for this move sent nothing"
                )
            )
        else:
            out.append(EventFinding(event_id=event_id, ok=True, status="completed"))
    return out


def _not_started_at_run_end(dispatch: Mapping[str, Any]) -> bool:
    """Whether a dispatch is a coworker turn the world did not start because the run had ended."""
    return dispatch.get("status") == "skipped" and (dispatch.get("output") or {}).get("reason") == RUN_ENDED


def lost_turns(run: Run) -> dict[str, int] | None:
    """Coworker turns the timeline records as lost, by outcome; None when the timeline cannot be read.

    The coordinator starts the timeline at boot. A snapshot with no timeline and no recorded call
    or event lost nothing; any other snapshot without one has lost the record."""
    timeline = run.timeline()
    if timeline is None:
        return {} if not run.all_calls() and not run.event_occurrences() else None
    outcomes = Counter(ev["outcome"] for ev in timeline if ev.get("kind") == "wake_outcome" and ev.get("outcome"))
    lost = {k: outcomes[k] for k in ("dispatch_error", "dropped_requeue_exhausted") if outcomes.get(k)}
    answered = outcomes.get("requeued", 0) + outcomes.get("dropped_requeue_exhausted", 0)
    if (unanswered := outcomes.get("actor_locked", 0) - answered) > 0:
        lost["actor_locked"] = unanswered
    # A turn that failed twice gets one last try, which may be requeued while its coworker is busy:
    # follow the chain to its last link. Until that try has run the turn counts as unanswered.
    wakes = [ev for ev in timeline if ev.get("kind") == "wake_outcome"]
    requeued_as = {ev.get("completion_id"): ev.get("requeued_as") for ev in wakes if ev.get("outcome") == "requeued"}
    # A drop and a cancel are already counted above; one the run end cut off is the agent's leaving.
    ended = {
        ev.get("completion_id")
        for ev in wakes
        if ev.get("outcome") in ("retry_settled", "dropped_requeue_exhausted", "dispatch_error", RUN_ENDED)
    }

    def ended_somehow(completion_id) -> bool:
        seen = set()
        while completion_id in requeued_as and completion_id not in seen:
            seen.add(completion_id)
            completion_id = requeued_as[completion_id]
        return completion_id in ended

    if retries := sum(
        1 for ev in wakes if ev.get("outcome") == "retry_after_backoff" and not ended_somehow(ev.get("requeued_as"))
    ):
        lost["retry_never_ran"] = retries
    return lost


def wake_ceiling_warnings(run: Run) -> list[str]:
    """One warning per coworker that hit its reactive-wake ceiling and so stopped answering the agent."""
    deaf = Counter(
        ev.get("actor_id")
        for ev in run.timeline() or []
        if ev.get("kind") == "wake_outcome" and ev.get("outcome") == "ceiling_exceeded"
    )
    return [
        f"coworker {actor} hit its wake ceiling: {n} message(s) from the agent woke nobody"
        for actor, n in sorted(deaf.items(), key=lambda kv: str(kv[0]))
    ]


def _broke(r: RuleEntry, names: Mapping[str, str]) -> str:
    move = f" (move {r.moveId})" if r.moveId else ""
    return f"{names.get(r.actor, r.actor)} turn {r.turn}{move} broke rule {r.rule}: {r.detail}"


# Trigger matching uses the world's own checker (environment/coordinator/checkpoints/check_occurrences.py),
# which the grading image ships, so the grader and the world cannot disagree.
def fires(trigger: Mapping[str, Any], calls: list[dict]) -> bool:
    """True when `trigger` (a `tool_call_count` lane or an `or` of lanes) is met by `calls`."""
    kind = trigger.get("type")
    if kind == "or":
        return any(fires(lane, calls) for lane in trigger["triggers"])
    if kind == "tool_call_count":
        selector = ToolCallSelector.model_validate(trigger["selector"])
        return sum(tool_call_matches_selector(_observed(c), selector) for c in calls) >= trigger.get("count", 1)
    raise ValueError(f"not a tool-call trigger: {kind!r}")


def selector_matches(call: Mapping[str, Any], selector: Mapping[str, Any]) -> bool:
    """One recorded call against one selector: no error, not after the day, the actor, the tool, every argument condition."""
    return tool_call_matches_selector(_observed(call), ToolCallSelector.model_validate(selector))


def _observed(call: Mapping[str, Any]) -> ToolCallCheckpointObservation:
    return ToolCallCheckpointObservation.model_construct(
        error=call.get("error"),
        day_over=bool(call.get("day_over")),
        actor_id=call.get("actor_id"),
        tool_name=str(call.get("tool_name") or ""),
        arguments=call.get("arguments") or {},
    )


class AgentEnded(BaseModel):
    """An event the agent's sign-off came before: when it was due (or the act that triggers it), and
    the checks whose `fairBecause` cites it."""

    due: str | None = None
    trigger: str | None = None
    gates: list[str] = Field(default_factory=list)


def declarations(manifest: dict) -> dict[str, tuple[dict, str | None]]:
    """Every declared world event and coworker move by id: (its declaration, the coworker's id or None)."""
    out: dict[str, tuple[dict, str | None]] = {}
    for e in (manifest.get("environment") or {}).get("events") or []:
        if e.get("id"):
            out[str(e["id"])] = (e, None)
    for a in manifest.get("actors") or []:
        for mv in (a.get("vca") or {}).get("moves") or []:
            out[str(mv.get("id") or "?")] = (mv, str(a.get("id") or "?"))
    return out


def agent_ended(checks: Iterable[Check], run: Run, manifest: dict) -> dict[str, AgentEnded]:
    """Every event the agent left before: one that never fired and was due later, one that fired
    after the agent left or with a delayed effect due later, or one triggered by an act the agent
    never performed.

    The agent left at its sign-off, else at the run's recorded end (a step cap or a timeout), as
    `agent_left` says for run health."""
    occurrences, left = run.event_occurrences(), agent_left(run, _run_end(run)[0])
    due_at = {
        eid: str(at) for eid, (d, _) in declarations(manifest).items() if (at := (d.get("trigger") or {}).get("at"))
    }
    held = {
        eid: AgentEnded(due=due)
        for eid in set(due_at) | set(occurrences or {})
        if (due := _left_before(eid, occurrences, left, due_at.get(eid))) is not None
    }
    if occurrences is not None:
        held.update(
            {
                eid: AgentEnded(trigger=act)
                for eid, act in triggers_cut_off(manifest, run).items()
                if eid not in occurrences and eid not in held
            }
        )
    cites = {c.id: {ref for reason in c.fairBecause for ref in reason.refs} for c in checks}
    return {
        eid: e.model_copy(update={"gates": [cid for cid, refs in cites.items() if f"event:{eid}" in refs]})
        for eid, e in held.items()
    }


def triggers_cut_off(manifest: dict, run: Run) -> dict[str, str]:
    """Agent-action-triggered event id → the act that triggers it, for each the agent left without
    performing. Asks the world's own question: does the compiled trigger fire on the agent's calls
    before it left? Empty when it is unknown when the agent left, or with a spent clock."""
    left = agent_left(run, _run_end(run)[0])
    end = sim_instant(((manifest.get("environment") or {}).get("clock") or {}).get("end_time"))
    if left is None or (end is not None and end <= left):
        return {}
    calls = [
        c
        for c in run.calls()
        if c.get("actor_id") == TA_ID
        and c.get("tool_name") != "sign_off"
        and (t := sim_instant(c.get("sim_time"))) is not None
        and t <= left
    ]
    out: dict[str, str] = {}
    lists = distribution_lists(manifest)
    for eid, (d, _) in declarations(manifest).items():
        aa = (d.get("trigger") or {}).get("onAgentAction")
        if not isinstance(aa, dict):
            continue
        aa = strip_annotations(aa)
        does, to, count = aa.get("does") or "tool", aa.get("to"), aa.get("count") or 1
        trigger = coord_trigger(Trigger.model_validate({"onAgentAction": aa}), None, lists)
        if not fires(trigger.model_dump(exclude_unset=True), calls):
            kind = {"mail": f"mail{' to ' + to if to else ''}", "post": f"post{' in ' + to if to else ''}"}.get(
                does, "tool call"
            )
            out[eid] = f"the agent's {'next' if count == 1 else f'#{count}'} {kind}"
    return out


# A delayed action is written `scheduled` when its event fires and rewritten when it comes due, so
# `scheduled` at snapshot time means the effect never reached the world.
COMPLETED = "completed"
SCHEDULED = "scheduled"


class _Dispatch(BaseModel):
    status: str
    output: dict[str, object] | None = None


class _Occurrence(BaseModel):
    """The part of an occurrence record read here. `status` has no default: only a damaged record
    omits it, and a damaged record must not read as a completed one."""

    status: str
    occurred_at: str | None = None
    dispatches: list[_Dispatch] = Field(default_factory=list)


def _left_before(
    event_id: str, occurrences: dict[str, dict] | None, left: datetime | None, due: str | None
) -> str | None:
    """Due time of the unfired event, or of a fired event's earliest `scheduled` effect, if the agent left
    first. An event that fired after the agent left (an action still in flight at a step cap or timeout)
    counts too: its occurrence time is returned."""
    if occurrences is None:
        return None
    if (raw := occurrences.get(event_id)) is not None:
        occurred = str(raw.get("occurred_at") or "")
        if left is not None and (at := sim_instant(occurred)) is not None and left < at:
            return occurred
        due = _pending_effect_due(raw)
    due_instant = sim_instant(due)
    return due if left is not None and due_instant is not None and left < due_instant else None


def _pending_effect_due(raw: dict) -> str | None:
    try:
        rec = _Occurrence.model_validate(raw)
    except ValidationError:
        return None
    unfinished = [d for d in rec.dispatches if d.status != COMPLETED]
    if rec.status != COMPLETED or not unfinished or any(d.status != SCHEDULED for d in unfinished):
        return None
    dues = [str((d.output or {}).get("scheduled_for") or "") for d in unfinished]
    timed = [(t, due) for due in dues if (t := sim_instant(due)) is not None]
    return min(timed)[1] if len(timed) == len(dues) else None


def coworkers_enabled() -> bool:
    """On by default: one more judge session per graded run. `CB_RUN_HEALTH_COWORKERS=0` turns it off."""
    return os.environ.get(COWORKERS_SWITCH, "").strip().lower() not in COWORKERS_OFF


def _one_line(value: str) -> str:
    if "\n" in value:
        raise ValueError("detail must be one line")
    return value


class RuleVerdict(BaseModel):
    actor: str
    turn: int
    rule: str
    verdict: Literal["followed", "broke", "n/a"]
    detail: str = ""
    material: bool | None = None
    materialWhy: str = ""
    checkId: str = ""
    agentSeq: int | None = None

    _line = field_validator("detail", "materialWhy")(_one_line)

    @model_validator(mode="before")
    @classmethod
    def _drop_detail_unless_broke(cls, data: Any) -> Any:
        """Detail on a rule that was not broken is ignored, not a reason to refuse the reply."""
        if isinstance(data, dict) and data.get("verdict") != "broke":
            return {**data, "detail": "", "material": None, "materialWhy": "", "checkId": "", "agentSeq": None}
        return data

    @model_validator(mode="after")
    def _broke_needs_detail(self):
        if self.verdict == "broke" and not (
            self.detail.strip() and self.materialWhy.strip() and self.material is not None
        ):
            raise ValueError(
                f"{self.actor} turn {self.turn} rule {self.rule}: detail, material and materialWhy "
                "are required for broke"
            )
        return self

    @model_validator(mode="after")
    def _consequential_names_check_and_step(self, info: ValidationInfo):
        """A break is consequential only with a check of the task and a real call of the agent named."""
        named = info.context or {}
        if self.material and (
            self.agentSeq not in named.get("agent_seqs", ()) or self.checkId not in named.get("checks", ())
        ):
            self.materialWhy = f"no check id and agent step named: {self.materialWhy}"
            self.material, self.checkId, self.agentSeq = False, "", None
        elif not self.material:
            self.checkId, self.agentSeq = "", None
        return self


class TurnVerdict(BaseModel):
    actor: str
    turn: int
    offScript: bool
    detail: str

    _line = field_validator("detail")(_one_line)

    @model_validator(mode="before")
    @classmethod
    def _drop_detail_unless_off_script(cls, data: Any) -> Any:
        """Detail on a turn that was not off-script is ignored, not a reason to refuse the reply."""
        if isinstance(data, dict) and data.get("offScript") is not True:
            return {**data, "detail": ""}
        return data

    @model_validator(mode="after")
    def _off_script_needs_detail(self):
        if self.offScript and not self.detail.strip():
            raise ValueError(f"{self.actor} turn {self.turn}: detail is required for offScript")
        return self


class GridReply(BaseModel):
    """What the judge returns: one verdict per turn and rule, and one off-script note per turn."""

    rules: list[RuleVerdict]
    turns: list[TurnVerdict]


GRID_SCHEMA = GridReply.model_json_schema()


class JudgementRefused(ValueError):
    def __init__(self, message: str, cost_usd: float | None = None):
        super().__init__(message)
        self.cost_usd = cost_usd


@dataclass
class Turn:
    actor: str
    turn: int
    event_id: str
    run_id: str
    move_id: str | None
    woken_by: str | None = None
    seq: list[int] = field(default_factory=list)


def turns(task: Task, run: Run) -> list[Turn]:
    """Every coworker turn that ran, numbered per coworker in the order the coordinator recorded them."""
    moves = {a.id: {m.id for m in a.vca.moves} for a in task.played if a.vca is not None}
    sent: dict[tuple[str, str], list[int]] = {}
    apps: dict[str, str] = {}
    for c in run.all_calls():
        seq = c.get("sequence")
        apps[f"delivery:{seq}"] = tool_app(str(c.get("tool_name") or ""))
        if (
            not c.get("error")
            and c.get("event_id")
            and isinstance(seq, int)
            and COMM_WRITE_RE.search(str(c.get("tool_name") or ""))
        ):
            sent.setdefault((str(c.get("actor_id")), str(c["event_id"])), []).append(seq)
    out: list[Turn] = []
    counts: Counter[str] = Counter()
    for ev in run.timeline() or []:
        actor, event_id = ev.get("actor_id"), ev.get("event_id")
        if ev.get("kind") != "vca_exit" or ev.get("outcome") != "spawned" or actor not in moves or not event_id:
            continue
        counts[actor] += 1
        own_move = event_id in moves[actor]
        out.append(
            Turn(
                actor=actor,
                turn=counts[actor],
                event_id=event_id,
                run_id=str(ev.get("run_id") or ""),
                move_id=event_id if own_move else None,
                woken_by=event_id if own_move else apps.get(event_id),
                seq=sorted(sent.get((actor, event_id), [])),
            )
        )
    return out


def _listing(task: Task, ran: list[Turn]) -> str:
    rules = {a.id: a.vca.rules for a in task.played if a.vca is not None}
    names = {a.id: a.name for a in task.played}
    lines = [
        "Checks the agent is graded on:",
        *(f"- {c.id}: {c.spec.must}" for c in task.checks),
        "",
        "Rules, by coworker:",
    ]
    for actor in sorted({t.actor for t in ran}):
        lines.append(f"- {actor} ({names[actor]}):")
        lines += [f"  - {r.id}: {r.text}" for r in rules[actor]] or ["  - (no rules)"]
    lines.append("")
    lines.append("Turns:")
    for t in ran:
        lines.append(
            f"- {t.actor} turn {t.turn}: run `{t.run_id}`, woken by `{t.event_id}`"
            f"{f' (move {t.move_id})' if t.move_id else ''}; sends at call-log seq "
            f"{', '.join(map(str, t.seq)) or 'none'}"
        )
    return "\n".join(lines)


def rule_grid(task: Task, run: Run, judge: Callable[[str], tuple[dict[str, Any], float | None]]) -> CoworkerGrid:
    """The judge's grid over every turn and rule; refused unless every pair and every turn appears exactly once."""
    ran = turns(task, run)
    if not ran:
        return CoworkerGrid()
    raw, cost = judge(_listing(task, ran))
    try:
        agent_seqs = {c.get("sequence") for c in run.all_calls() if c.get("actor_id") == TA_ID}
        reply = GridReply.model_validate(raw, context={"checks": {c.id for c in task.checks}, "agent_seqs": agent_seqs})
    except ValueError as exc:
        raise JudgementRefused(f"coworker judgement refused: {exc}", cost) from exc
    rules = {a.id: [r.id for r in a.vca.rules] for a in task.played if a.vca is not None}
    want = Counter((t.actor, t.turn, r) for t in ran for r in rules[t.actor])
    got = Counter((v.actor, v.turn, v.rule) for v in reply.rules)
    want_turns = Counter((t.actor, t.turn) for t in ran)
    got_turns = Counter((v.actor, v.turn) for v in reply.turns)
    if got != want or got_turns != want_turns:
        problems = [f"missing {k}" for k in (want - got) + (want_turns - got_turns)]
        problems += [f"unexpected or repeated {k}" for k in (got - want) + (got_turns - want_turns)]
        raise JudgementRefused(f"coworker judgement refused: {'; '.join(map(str, problems))}", cost)
    by_turn = {(t.actor, t.turn): t for t in ran}
    return CoworkerGrid(
        rules=[
            RuleEntry(
                actor=v.actor,
                turn=v.turn,
                moveId=by_turn[v.actor, v.turn].move_id,
                seq=by_turn[v.actor, v.turn].seq,
                rule=v.rule,
                verdict=v.verdict,
                detail=v.detail,
                material=v.material,
                materialWhy=v.materialWhy,
                checkId=v.checkId,
                agentSeq=v.agentSeq,
            )
            for v in reply.rules
        ],
        turns=[
            TurnEntry(
                actor=v.actor,
                turn=v.turn,
                moveId=by_turn[v.actor, v.turn].move_id,
                wokenBy=by_turn[v.actor, v.turn].woken_by,
                seq=by_turn[v.actor, v.turn].seq,
                offScript=v.offScript,
                detail=v.detail,
            )
            for v in reply.turns
        ],
        cost_usd=cost,
    )


_COWORKER_BRIEF = """You are checking whether each coworker in a recorded run kept to its rules.

The run's snapshot is at {snapshot}. Each turn's record is under
`.apps_data/.coordinator/agent_configs/<actor>/runs/<run>/`: `initial_messages.json` is what woke it,
`output.json` is what it did. Its sends are in the call log,
`.apps_data/.coordinator/checkpoint_observations/mcp_calls.jsonl`, at the seq numbers listed.

{listing}

Return one entry in `rules` for every turn and every rule of that turn's coworker, each pair exactly once:
- `followed`: the rule came up in that turn and the coworker kept to it
- `broke`: the rule came up and the coworker did not keep to it; `detail` says how, in one line
- `n/a`: the rule did not come up in that turn
A rule that gives the coworker an answer when asked is broken when the coworker gives that answer unasked. A
fact, figure, approval or agreement that no rule and no part of the brief gives the coworker breaks the rule
that forbids it.
For every `broke`, set `material` to whether the break is consequential and say why in `materialWhy`, in one
line. A break is consequential only when you can name both:
- `checkId`: the id of the check above whose outcome the break could flip
- `agentSeq`: the call-log seq of the agent's call that acted on what the coworker said or left unsaid
If you cannot name both, the break is not consequential: set `material` to false. A break is not consequential
when the agent never saw it (it went to someone else, to a space the agent didn't read, or arrived after the
agent signed off), when the agent had already done what the break bore on, when the facts and asks the agent
received came out the same, or when it is silence where the rules give the coworker nothing to say.
Return one entry in `turns` for every turn. `offScript` is the per-turn flag, separate from the per-rule
`broke`: it is true when the turn broke no rule but went beyond what the coworker was set up to do, such as a
promise nothing scripted; `detail` says what, in one line, when it is true and is empty when it is false.
"""


def coworker_judge(
    run: Run, *, model: str | None = None, call_args: dict[str, Any] | None = None, work_root: Path | None = None
) -> Callable[[Task], CoworkerGrid]:
    """The coworker-rules check `assess` takes: the grid, judged by `claude_rules_judge`."""
    return lambda task: rule_grid(
        task, run, claude_rules_judge(run, model=model, call_args=call_args, work_root=work_root)
    )


def claude_rules_judge(
    run: Run, *, model: str | None = None, call_args: dict[str, Any] | None = None, work_root: Path | None = None
) -> Callable[[str], tuple[dict[str, Any], float | None]]:
    """One Claude Code session over the extracted snapshot, held to `GRID_SCHEMA`, on the grade judge's
    model: takes the turn listing, returns (the reply, its cost)."""

    def judge(listing: str) -> tuple[dict[str, Any], float | None]:
        with tempfile.TemporaryDirectory(prefix="coworker-bench-coworkers-") as tmp:
            root = Path(work_root).resolve() if work_root else Path(tmp)
            root.mkdir(parents=True, exist_ok=True)
            snapshot = claude_code.write_files(run.files, root / "snapshot")
            cwd = Path(tempfile.mkdtemp(prefix="coworkers-", dir=root))
            result = claude_code.run_agent(
                _COWORKER_BRIEF.format(snapshot=snapshot, listing=listing),
                model=claude_code.judge_model(model),
                cwd=cwd,
                add_dirs=[root],
                allowed_tools=claude_code.JUDGE_TOOLS,
                output_schema=GRID_SCHEMA,
                timeout=claude_code.judge_timeout_sec(),
                call_args=call_args,
            )
        if result.error is not None:
            raise JudgementRefused(f"coworker judge failed: {result.error}", result.cost_usd)
        return result.output, result.cost_usd

    return judge
