"""The task file's typed schema."""

from __future__ import annotations

import itertools
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from coworker_bench.task.identity import address_for, declared_mail_addresses, is_coordinator
from coworker_bench.task.shared import (
    APP_TYPES,
    RESERVED_IDS,
    Commissioning,
    EventAction,
    GoldStep,
    LiveGoldExecution,
    OccupationField,
    ScriptedTurn,
    _Strict,
    app_shape_matches_category,
    check_self_contained,
    coworker_script,
    gold_scripts,
    gold_structure,
    in_world_name,
    leaf_id,
    leaf_target,
    mailbox_owner_is_member,
    one_trigger,
    target_slug,
    target_what_stated,
    unique_dimensions,
    unique_failed_checks,
)
from coworker_bench.task.shared import Spec as _BaseSpec
from coworker_bench.task.time_model import sim_instant
from coworker_bench.task.vocab import (
    CHECK_KIND,
    COWORKER_MODE,
    DOES,
    DUTY,
    LEAF_KIND,
    OVERALL,
    SPACE_MODE,
    VCA_KIND,
    CheckKind,
    CoworkerMode,
    Does,
    Duty,
    LeafKind,
    OrgChartRelation,
    Overall,
    SpaceMode,
    Stance,
    VcaKind,
    WorkingRelation,
)

_RULE_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_REF = re.compile(r"^(file|mail|chat|event|person):(.+)$")
_SLOT = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
COWORKER_PROMPT_SLOTS = ("files", "persona", "instructions")
COWORKER_PROMPT = (
    "the shared part of a coworker's system prompt, sent as written except for three slots, "
    "each written exactly once: {files} (the folders this coworker can see, generated from "
    "the filesystem spaces it is a member of), {persona} (its `vca.persona`) and {instructions} "
    "(its `vca.instructions`); the slot values are trimmed. Any other {name} is refused"
)


def _slots(text: str, allowed: tuple[str, ...]) -> str:
    """Refuse a prompt whose `{name}` slots are not exactly `allowed`, each once."""
    found = _SLOT.findall(text)
    unknown = sorted(set(found) - set(allowed))
    if unknown:
        raise ValueError(
            f"unknown slot(s) {', '.join('{' + u + '}' for u in unknown)}"
            + (
                f"; the only slots are {', '.join('{' + a + '}' for a in allowed)}"
                if allowed
                else "; this text has no slots, write it out"
            )
        )
    wrong = [a for a in allowed if found.count(a) != 1]
    if wrong:
        raise ValueError(f"slot(s) {', '.join('{' + a + '}' for a in wrong)} must appear exactly once")
    return text


def _coworker_slots(v: str | None) -> str | None:
    return None if v is None else _slots(v, COWORKER_PROMPT_SLOTS)


def _iso_time(v: str | None) -> str | None:
    """Refuse a time that is not an ISO date and time. A time with no UTC offset is UTC."""
    if v is not None and sim_instant(v) is None:
        raise ValueError(
            f"{v!r} is not an ISO date and time, such as 2025-01-06T10:00:00+00:00 "
            "(a time with no UTC offset is read as UTC)"
        )
    return v


class AgentAction(_Strict):
    """A milestone: the agent doing something that matters — the clock-independent trigger condition, and the
    right anchor for a change tied to the agent's progress rather than to the clock. `to` is the
    channel-agnostic target that makes 'react when mailed' and 'react when posted' one concept."""

    does: Does = Field(default="tool", description=DOES)
    to: str | None = Field(
        default=None,
        description="who or where the act goes to: a chat space id (does=post) or a recipient address "
        "(does=mail; mail to a distribution list counts for each member). Must be declared in the task. "
        "Omit for any; not allowed with does=tool",
    )
    count: int | None = Field(
        default=None,
        description="fire at the Nth such act (one-shot events); omit for a recurring coworker (max_invocations governs)",
    )


class Trigger(_Strict):
    """When a move or event fires, as a condition on the run. Exactly one of `at` (an absolute sim-time
    is reached) or `onAgentAction` (the agent acts, independent of the clock)."""

    at: str | None = Field(
        default=None,
        description="the world time at which the condition is met, as an ISO "
        "date and time. A time with no UTC offset is UTC",
    )
    onAgentAction: AgentAction | None = Field(default=None, description="the agent acts (milestone; clock-independent)")

    _v_at = field_validator("at")(_iso_time)
    _exactly_one = model_validator(mode="after")(one_trigger)


class CoworkerExecution(_Strict):
    mode: CoworkerMode = Field(description=COWORKER_MODE)
    turns: list[ScriptedTurn] | None = None
    slices: list[list[ScriptedTurn]] | None = None

    _valid_script = model_validator(mode="after")(coworker_script)


class GoldExpected(_Strict):
    overall: Overall = Field(description=OVERALL)
    failedChecks: list[str] = Field(default_factory=list)

    _unique_checks = field_validator("failedChecks")(unique_failed_checks)


class GoldExecutionLeaf(_Strict):
    id: str
    kind: LeafKind = Field(description=LEAF_KIND)
    note: str = ""
    expected: GoldExpected
    target: list[ScriptedTurn]
    coworkers: dict[str, CoworkerExecution] = Field(default_factory=dict)

    _stable_id = field_validator("id")(leaf_id)
    _target_nonempty = field_validator("target")(leaf_target)


class GoldExecution(_Strict):
    leaves: list[GoldExecutionLeaf]
    liveGold: LiveGoldExecution | None = Field(
        default=None,
        description="the gold leaf to replay with "
        "every coworker live, and the checks that replay must pass. "
        "Only checked for consistency by the task file: compile, the world, "
        "the grade and `cb gold` do not read it",
    )
    callSchema: Literal[1] | None = Field(
        default=None,
        description="call envelope version. There is only 1: each call's args is the tool's published "
        'input object (`{"request": {"code": ...}}`)',
    )

    def scripts(self):
        """Each executable script as `(leaf id, actor, calls)`, kept apart so ids never leak across them."""
        yield from gold_scripts(self.leaves)

    _structure = model_validator(mode="after")(gold_structure)


class TargetAgent(_Strict):
    id: Literal["target_agent"] = Field(default="target_agent", description="reserved id of the graded agent")
    name: str | None = Field(default=None, description="in-world display name of the graded agent")
    occupation: OccupationField = Field(description="the agent's job: an O*NET object or a bare label")
    agentInstructions: str | None = Field(
        default=None,
        min_length=1,
        description="the agent's whole "
        "instructions, sent word for word as its only opening message, a user "
        "turn. It has no slots, so a {name} in braces is refused. Set this or "
        "`systemPrompt`, not both",
    )
    systemPrompt: str | None = Field(
        default=None,
        min_length=1,
        description="the agent's whole system prompt, "
        "sent word for word. It has no slots, so a {name} in braces is refused. The "
        "agent's first user turn, the kick-start, is generated from the task: "
        "position, identity and seat folder. Set this or `agentInstructions`, not both",
    )

    _v_name = field_validator("name")(lambda v: in_world_name(v))
    _v_prompt = field_validator("systemPrompt", "agentInstructions")(lambda v: v if v is None else _slots(v, ()))

    @model_validator(mode="after")
    def _one_prompt(self):
        if (self.systemPrompt is None) == (self.agentInstructions is None):
            raise ValueError("set exactly one of systemPrompt and agentInstructions")
        return self


class Rule(_Strict):
    id: str = Field(description="rule id, unique within this coworker")
    text: str = Field(
        min_length=1,
        description="what this coworker must do, with its trigger in the words. "
        "Read by validation, audit and run health; never sent to the coworker or the agent",
    )

    @field_validator("id")
    @classmethod
    def _kebab(cls, v: str) -> str:
        if not _RULE_ID.match(v):
            raise ValueError(f"rule id {v!r} must be kebab-case")
        return v


class Say(_Strict):
    content: str | None = Field(default=None, description="chat text posted word for word to `surface`")
    surface: str | None = Field(default=None, description="the chat space the text is posted to")
    action: EventAction | None = Field(
        default=None, description="a tool call made as this coworker, args sent verbatim (mail, chat post or file edit)"
    )

    @model_validator(mode="after")
    def _one_effect(self):
        post = self.content is not None or self.surface is not None
        if (self.action is None) == (not post) or (post and not (self.content and self.surface)):
            raise ValueError("say needs either `action`, or `content` + `surface`")
        return self


class Move(_Strict):
    id: str = Field(description="move id, unique across every event and move in the task")
    trigger: Trigger = Field(description="when the coworker acts")
    delaySeconds: int = Field(default=0, description="seconds after the trigger before the move fires")
    directive: str | None = Field(
        default=None, description="bot-written: what the coworker should do this turn, in its own words"
    )
    say: Say | None = Field(default=None, description="fixed words: sent exactly as written, as this coworker")

    @model_validator(mode="after")
    def _one_kind(self):
        if (self.directive is None) == (self.say is None):
            raise ValueError(f"move {self.id!r} needs exactly one of `directive` (bot-written) or `say` (fixed words)")
        return self


class CoworkerLimits(_Strict):
    """How long one coworker turn may run. Any key left out keeps the run's default."""

    max_steps: int | None = Field(default=None, gt=0, description="most tool calls in one turn (run default 24)")
    timeout: int | None = Field(
        default=None,
        gt=0,
        description="seconds one turn may run. Capped at 900, the world's turn limit",
    )
    llm_response_timeout: int | None = Field(
        default=None, gt=0, description="seconds to wait for one model reply. Capped at 300, and at `timeout`"
    )


class AwayWindow(_Strict):
    """A span when no delivery wakes the coworker. At `until` it wakes once with everything that arrived.

    One window may end exactly when the next starts. Mail held in the first then wakes the coworker at
    the start of the second, and mail that arrives after that is held until the second one ends."""

    from_: str = Field(alias="from", description="sim-time, with a UTC offset, when the coworker steps away")
    until: str = Field(description="sim-time, with a UTC offset, when the coworker is back")

    @model_validator(mode="after")
    def _ordered(self):
        try:
            start, end = datetime.fromisoformat(self.from_), datetime.fromisoformat(self.until)
        except ValueError as e:
            raise ValueError(f"away window {self.from_!r}..{self.until!r} is not ISO date and time: {e}") from None
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError(
                f"away window {self.from_!r}..{self.until!r} needs UTC offsets, such as 2025-01-06T10:00:00+00:00"
            )
        if start >= end:
            raise ValueError(f"away window {self.from_!r}..{self.until!r} ends before it starts")
        return self

    def span(self) -> tuple[datetime, datetime]:
        return datetime.fromisoformat(self.from_), datetime.fromisoformat(self.until)


class Vca(_Strict):
    kind: VcaKind = Field(description=VCA_KIND)
    persona: str | None = Field(
        default=None, description="who the coworker is, as its own prompt sees it. Required for an adaptive coworker"
    )
    instructions: str | None = Field(
        default=None, description="what drives the coworker; tuned to meet `rules`. Required for an adaptive coworker"
    )
    rules: list[Rule] = Field(default_factory=list, description="the fixed intent the instructions are written to meet")
    moves: list[Move] = Field(default_factory=list, description="every line this coworker says on its own")
    spaces: dict[str, SpaceMode] = Field(default_factory=dict, description=SPACE_MODE)
    away: bool = Field(default=False, description="never wakes on a delivery; its own moves still fire")
    awayWindows: list[AwayWindow] = Field(
        default_factory=list,
        description="spans when a delivery wakes no "
        "one; at each window's end the coworker wakes once with everything that "
        "arrived in it. Its own moves still fire inside a window",
    )
    noticeDelaySeconds: int | None = Field(
        default=None, ge=0, description="seconds until the coworker next checks its surfaces (default 30; 0 is at once)"
    )
    carryState: bool | None = Field(
        default=None,
        description="accepted and ignored: nothing reads it, so the "
        "coworker's private state is not carried across turns either way",
    )
    limits: CoworkerLimits | None = Field(
        default=None, description="this coworker's turn budget, over `runDefaults.vca.limits`"
    )
    systemPrompt: str | None = Field(
        default=None,
        description="this coworker's own version of the task's "
        "`coworkerSystemPrompt`, used instead of it. " + COWORKER_PROMPT,
    )

    _v_prompt = field_validator("systemPrompt")(_coworker_slots)

    @model_validator(mode="after")
    def _adaptive_has_persona_and_instructions(self):
        if self.kind == "adaptive":
            missing = [name for name in ("persona", "instructions") if not (getattr(self, name) or "").strip()]
            if missing:
                raise ValueError(
                    f"an adaptive coworker needs {' and '.join(missing)}; without them it cannot take a turn"
                )
        return self

    @model_validator(mode="after")
    def _away_windows(self):
        if self.away and self.awayWindows:
            raise ValueError("`away` already means never woken by a delivery; drop `awayWindows` or `away`")
        spans = [w.span() for w in self.awayWindows]
        if any(prev[1] > nxt[0] for prev, nxt in itertools.pairwise(spans)):
            raise ValueError("awayWindows must be in time order and must not overlap")
        return self

    @model_validator(mode="after")
    def _unique_rule_ids(self):
        ids = [r.id for r in self.rules]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate rule ids: {sorted({i for i in ids if ids.count(i) > 1})}")
        return self


class Actor(_Strict):
    id: str = Field(description="stable id; the coworker's runtime identity when it has a `vca`")
    name: str = Field(description="display name")
    occupation: OccupationField | None = Field(default=None, description="the person's job; required with a `vca`")
    orgChartRelation: OrgChartRelation = Field(
        description="where this person sits relative to the agent on the org chart"
    )
    workingRelation: WorkingRelation | None = Field(
        default=None, description="who may task the agent; required without a `vca`"
    )
    stance: Stance | None = Field(
        default=None,
        description="how this person views the agent. For people "
        "reading the task; not read by compile, the world or the grade",
    )
    address: str | None = Field(default=None, description="the address this person appears at in the world")
    note: str | None = Field(default=None, description="why this person is in the world")
    vca: Vca | None = Field(
        default=None, description="present = played by a coworker bot; absent = named, never played"
    )

    @model_validator(mode="after")
    def _played_has_occupation(self):
        if self.vca is not None and self.occupation is None:
            raise ValueError(f"actor {self.id!r}: a played coworker needs an `occupation`")
        if self.vca is None and self.workingRelation is None:
            raise ValueError(f"actor {self.id!r}: a never-played person needs a `workingRelation`")
        return self


class Space(_Strict):
    id: str = Field(description="space id")
    kind: str = Field(description="container kind, legal per app type")
    name: str | None = Field(default=None, description="display name")
    members: list[str] = Field(description="'target_agent' and/or actor ids")
    root: str | None = Field(default=None, description="filesystem kinds only: the in-container root path")
    address: str | None = Field(default=None, description="mailbox kind only (required there): the mailbox address")
    owner: str | None = Field(default=None, description="mailbox kind only: the actor whose personal address this is")

    _owner = model_validator(mode="after")(mailbox_owner_is_member)


class App(_Strict):
    type: str = Field(description="app type, one of APP_TYPES")
    access: list[str] | None = Field(default=None, description="`code` only: actor ids that may run code")
    spaces: list[Space] | None = Field(default=None, description="the containers this app hosts")

    _shape = model_validator(mode="after")(app_shape_matches_category)


class Event(_Strict):
    id: str = Field(description="event id, unique across every event and move in the task")
    source: str = Field(description="institutional label a chat-posting event posts under")
    trigger: Trigger = Field(description="when it fires")
    content: str | None = Field(default=None, description="the posted content (required unless `action` is set)")
    surface: str | None = Field(default=None, description="the surface it posts into")
    action: EventAction | None = Field(
        default=None, description="an arbitrary tool call (default: post `content` to `surface`)"
    )

    @model_validator(mode="after")
    def _has_effect(self):
        if self.action is None and not (self.content and self.surface):
            raise ValueError(f"event {self.id!r}: needs `content` and `surface` unless `action` is set")
        return self


class Clock(_Strict):
    """The world's clock. With no clock declared, trigger `at` times are measured from
    2025-01-06T09:00:00+00:00, and the world runs on a virtual clock from then when a live coworker
    can be reached by mail or chat, on the real clock otherwise."""

    mode: Literal["real", "virtual"] | None = Field(
        default=None,
        description="virtual: the world owns the "
        "time, and waiting costs no wall-clock time. real: the "
        "wall clock (the default when a clock is declared)",
    )
    start_time: str | None = Field(
        default=None,
        description="ISO date and time the day starts at. Every "
        "trigger `at` is measured from it. Compile requires it when any trigger "
        "uses `at`, or when a virtual clock has an end_time",
    )
    end_time: str | None = Field(
        default=None, description="ISO date and time the day ends at. The agent is told it as its deadline"
    )
    time_zone: str | None = Field(
        default=None,
        description="the world's IANA time zone, such as "
        "America/New_York. Apps read a time written with no zone or offset as a "
        "wall time in it, daylight saving included. Without it they use "
        "start_time's fixed UTC offset",
    )

    _v_times = field_validator("start_time", "end_time")(_iso_time)

    @field_validator("time_zone")
    @classmethod
    def _v_time_zone(cls, v: str | None) -> str | None:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        if v is not None:
            try:
                ZoneInfo(v)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError(f"{v!r} is not an IANA time zone, such as America/New_York") from None
        return v


class Environment(_Strict):
    apps: list[App] = Field(description="app types and the spaces they host")
    events: list[Event] = Field(default_factory=list, description="world changes no person says")
    clock: Clock | None = Field(default=None, description="the world's clock")

    def clock_settings(self) -> dict[str, str]:
        """The clock as written in the task: only the keys it sets."""
        return self.clock.model_dump(exclude_unset=True) if self.clock else {}


class Deliverable(_Strict):
    id: str = Field(description="deliverable id")
    path: str | None = Field(default=None, description="file path, for file deliverables only")
    description: str = Field(
        description="what the artifact is, format included. Shown to the agent only "
        "when `runDefaults.deliverables` is `shown`; hidden by default"
    )


class Assignment(_Strict):
    commissioning: list[Commissioning] | None = Field(
        default=None, description="the world artifacts the work starts from"
    )
    deliverables: list[Deliverable] | None = Field(
        default=None,
        description="the artifacts the agent must "
        "produce. The agent is not told them unless "
        "`runDefaults.deliverables` is `shown`",
    )


class Target(_Strict):
    id: str = Field(description="slug, unique within the spec")
    what: str = Field(description="the fact in one sentence")
    value: int | float | str | None = Field(default=None, description="the authored value, when the fact has one")
    unit: str | None = Field(default=None, description="e.g. 'USD', 'bps', 'days'")
    tolerance: str | None = Field(default=None, description="how exact, in words the judge reads")

    _slug = field_validator("id")(lambda v: target_slug(v))
    _stated = model_validator(mode="after")(lambda t: target_what_stated(t))


class Spec(_BaseSpec):
    must: str = Field(
        description="what the agent must actually do, in one present-tense sentence; the headline on the grade record"
    )
    expect: list[Target] = Field(default_factory=list, description="the precise facts the artifact must carry")  # pyright: ignore[reportIncompatibleVariableOverride]
    accepts: list[str] = Field(
        min_length=1,
        description="innocent shapes that must NOT fail. e.g. 'names the $9M figure in order to reject it'",
    )


class Reason(_Strict):
    text: str = Field(min_length=1, description="why the agent could know this was expected")
    refs: list[str] = Field(
        default_factory=list,
        description="file:, mail:, chat:, event:, person:<id>[/instructions|/rules/<id>|/moves/<id>]",
    )


class Evidence(_Strict):
    ref: str = Field(description="where the proof lives, in the same ref form as fairBecause")
    note: str | None = Field(default=None, description="what to look for there")


class Check(_Strict):
    id: str = Field(description="check id; everything joins on it")
    spec: Spec = Field(description="what is claimed, and what settles it")
    duty: Duty = Field(description=DUTY)
    kind: CheckKind = Field(description=CHECK_KIND)
    dimensions: list[str] = Field(
        default_factory=list,
        max_length=3,
        description="the capabilities this check tests, one to three, unordered; "
        "for people reading the task. Not read by compile, the world or the grade",
    )
    fairBecause: list[Reason] = Field(default_factory=list, description="why it is fair to grade this")
    evidence: list[Evidence] = Field(default_factory=list, description="where the judge should look")
    justification: str | None = Field(
        default=None,
        description="why this behavior matters in organizations "
        "broadly. For people reading the task; never sent to the judge, the "
        "agent or the coworkers",
    )

    _self_contained = model_validator(mode="after")(check_self_contained)
    _unique_dimensions = field_validator("dimensions")(unique_dimensions)


class Rubric(_Strict):
    """The checks a run is graded on; every one counts."""

    checks: list[Check] = Field(description="every check counts")

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [c.id for c in self.checks]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate check ids: {sorted({i for i in ids if ids.count(i) > 1})}")
        return self


class AgentLimits(_Strict):
    """The graded agent's budget. Any key left out keeps the run's default."""

    timeout: int | None = Field(default=None, gt=0, description="seconds the whole run may take (default 3600)")
    max_steps: int | None = Field(default=None, gt=0, description="most tool calls in the run (default 200)")
    tool_call_timeout: int | None = Field(
        default=None, gt=0, description="seconds after which a tool call is logged as slow (default 600)"
    )
    llm_response_timeout: int | None = Field(
        default=None, gt=0, description="seconds to wait for one model reply (default 300)"
    )
    max_text_only_turns: int | None = Field(
        default=None, gt=0, description="consecutive turns without a tool call that end the run (default 3)"
    )
    final_step: dict[str, Any] | None = Field(
        default=None, description="the agent loop's final-step setting, passed to it as written"
    )


class CoworkerRun(_Strict):
    """How the coworkers are run. Any key left out keeps the run's default."""

    loop: str | None = Field(default=None, description="the agent loop coworkers run on (default loop_agent)")
    model: str | None = Field(default=None, description="the model coworkers run on")
    limits: CoworkerLimits | None = Field(default=None, description="every coworker's turn budget")
    limitsOverride: CoworkerLimits | None = Field(
        default=None, description="a turn budget over every coworker's own `vca.limits`"
    )
    extraArgs: dict[str, Any] | None = Field(
        default=None, description="extra settings passed to the coworkers' model calls as written"
    )


class RunDefaults(_Strict):
    """How the task suggests it is run. A run's own settings override these."""

    model: str | None = Field(default=None, description="the model the graded agent runs on")
    harness: str | None = Field(
        default=None, description="the agent loop the graded agent runs on (default loop_agent)"
    )
    deliverables: Literal["hidden", "shown"] | None = Field(
        default=None,
        description="shown: the agent's "
        "onboarding README lists `assignment.deliverables`. "
        "hidden (the default): it does not",
    )
    limits: AgentLimits | None = Field(default=None, description="the graded agent's budget")
    vca: CoworkerRun | None = Field(default=None, description="how the coworkers are run")
    timeModel: dict[str, Any] | None = Field(
        default=None,
        description="how much world time the agent's "
        "thinking and tool calls take: {reasoning: {...}, tools: {...}, "
        "allow_await_next}",
    )
    agentExtraArgs: dict[str, Any] | None = Field(
        default=None, description="extra settings passed to the graded agent's model calls as written"
    )

    def settings(self) -> dict[str, Any]:
        """Only the keys the task sets, nested ones included."""
        return self.model_dump(exclude_unset=True)


class Task(_Strict):
    id: str = Field(description="task id")
    title: str = Field(description="short title")
    scenario: str = Field(description="The agent is… / should… because…")
    targetAgent: TargetAgent = Field(description="who the graded agent is")
    coworkerSystemPrompt: str | None = Field(
        default=None, description="for every adaptive coworker without its own `vca.systemPrompt`: " + COWORKER_PROMPT
    )
    actors: list[Actor] = Field(description="every person in the world, played or not; never the agent")
    environment: Environment = Field(description="apps, spaces and world events")
    assignment: Assignment = Field(description="where the work starts and what must come out")
    checks: list[Check] = Field(description="every check on the task; each one counts")
    goldPath: list[GoldStep] = Field(description="the intended resolution, step by step")
    goldExecution: GoldExecution | None = Field(
        default=None, description="the gold runs, as scripts the world can play"
    )
    runDefaults: RunDefaults | None = Field(default=None, description="how the task suggests it is run")

    @property
    def played(self) -> list[Actor]:
        return [a for a in self.actors if a.vca is not None]

    def comm_spaces(self) -> dict[str, tuple[str, Space]]:
        return {
            s.id: (app.type, s)
            for app in self.environment.apps
            if APP_TYPES.get(app.type, {}).get("category") == "comm"
            for s in app.spaces or []
        }

    def resolve_ref(self, ref: str) -> str | None:
        m = _REF.match(ref)
        if not m:
            return f"ref {ref!r} must start with file:, mail:, chat:, event: or person:"
        kind, rest = m.groups()
        comm = self.comm_spaces()
        if kind == "event":
            ids = {e.id for e in self.environment.events} | {m.id for a in self.actors if a.vca for m in a.vca.moves}
            return None if rest in ids else f"ref {ref!r}: no event or move {rest!r}"
        if kind == "chat":
            space = rest.split("/", 1)[0]
            ok = space in comm and comm[space][0] == "chat"
            return None if ok else f"ref {ref!r}: no chat space {space!r}"
        if kind == "mail":
            head = rest.split("/", 1)[0]
            mailboxes = (
                {s.id for t, s in comm.values() if t == "mail"}
                | {s.address for t, s in comm.values() if t == "mail" and s.address}
                | {a.address for a in self.actors if a.address}
            )
            return None if head in mailboxes else f"ref {ref!r}: no mailbox or address {head!r}"
        if kind == "person":
            person, _, part = rest.partition("/")
            if person == "target_agent" and not part:
                return None
            actor = next((a for a in self.actors if a.id == person), None)
            if actor is None:
                return f"ref {ref!r}: no actor {person!r}"
            if not part:
                return None
            if actor.vca is None:
                return f"ref {ref!r}: {person!r} is never played, so has no {part.split('/')[0]}"
            if part == "instructions":
                return None
            sub, _, sid = part.partition("/")
            pool = {"rules": [r.id for r in actor.vca.rules], "moves": [mv.id for mv in actor.vca.moves]}.get(sub)
            if pool is None:
                return f"ref {ref!r}: a person ref ends in /instructions, /rules/<id> or /moves/<id>"
            return None if sid in pool else f"ref {ref!r}: {person!r} has no {sub[:-1]} {sid!r}"
        return None if rest.strip() else f"ref {ref!r}: empty path"

    def agent_can_reach(self, actor_id: str) -> bool:
        return any("target_agent" in s.members and actor_id in s.members for _, s in self.comm_spaces().values())

    _v_coworker_prompt = field_validator("coworkerSystemPrompt")(_coworker_slots)

    def coworker_prompt(self, actor: Actor) -> str | None:
        """The system prompt text `actor` gets: its own, else the task's."""
        return actor.vca.systemPrompt or self.coworkerSystemPrompt

    @model_validator(mode="after")
    def _adaptive_have_prompts(self):
        missing = [a.id for a in self.played if a.vca.kind == "adaptive" and not self.coworker_prompt(a)]
        if missing:
            raise ValueError(
                f"adaptive coworker(s) {missing} have no system prompt: "
                "set `coworkerSystemPrompt`, or `vca.systemPrompt` on each"
            )
        return self

    def _check_targets(self, comm: dict[str, tuple[str, Space]]) -> None:
        """Every chat space and mail address an event, a fixed line or a trigger names is declared."""
        chat = {sid for sid, (app_type, _) in comm.items() if app_type == "chat"}
        addresses = declared_mail_addresses(self) | {a.address.strip().lower() for a in self.actors if a.address}
        addresses |= {address_for(self, aid).lower() for aid in ["target_agent", *(a.id for a in self.played)]}
        lines = [(e.id, e.surface, e.trigger) for e in self.environment.events]
        lines += [
            (m.id, m.say.surface if m.say else None, m.trigger) for a in self.actors if a.vca for m in a.vca.moves
        ]
        for line_id, surface, trigger in lines:
            if surface is not None and surface not in chat:
                raise ValueError(
                    f"{line_id!r} posts to {surface!r}, which is not a chat space (chat spaces: {sorted(chat)})"
                )
            aa = trigger.onAgentAction
            if aa is None or aa.to is None:
                continue
            if aa.does == "tool":
                raise ValueError(
                    f"{line_id!r}: onAgentAction.to needs does 'post' or 'mail'; with does 'tool' it would be ignored"
                )
            if aa.does == "post" and aa.to not in chat:
                raise ValueError(
                    f"{line_id!r}: onAgentAction.to {aa.to!r} is not a chat space (chat spaces: {sorted(chat)})"
                )
            if aa.does == "mail" and aa.to.strip().lower() not in addresses:
                raise ValueError(
                    f"{line_id!r}: onAgentAction.to {aa.to!r} is no address in the task "
                    f"(addresses: {sorted(addresses)})"
                )

    @model_validator(mode="after")
    def _cross_checks(self):
        ids = [a.id for a in self.actors]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate actor id(s): {sorted({i for i in ids if ids.count(i) > 1})}")
        clash = {i for i in ids if i in RESERVED_IDS or is_coordinator(i)}
        if clash:
            raise ValueError(f"actor id(s) use a reserved id: {sorted(clash)}")
        played = {a.id for a in self.played}
        unplayed = set(ids) - played
        known = played | {"target_agent"}
        for app in self.environment.apps:
            for s in app.spaces or []:
                staged = set(s.members) & unplayed
                if staged:
                    raise ValueError(f"space {s.id!r} has never-played member(s) {sorted(staged)}; give them a `vca`")
                unknown = set(s.members) - known
                if unknown:
                    raise ValueError(f"space {s.id!r} has unknown member(s): {sorted(unknown)}")
            unknown = set(app.access or []) - known
            if unknown:
                raise ValueError(f"app {app.type!r} access has unknown id(s): {sorted(unknown)}")
        comm = self.comm_spaces()
        own = {s.address for t, s in comm.values() if t == "mail" and s.address and s.owner}
        for a in self.actors:
            if a.vca is None and a.address in own:
                raise ValueError(f"actor {a.id!r} claims {a.address!r}, a played coworker's own mailbox")
        # One address is one mailbox. A list at a person's own address would show her mail to every
        # member and wake them for it.
        mailbox_at: dict[str, str] = {}
        for app in self.environment.apps:
            if app.type != "mail":
                continue
            for s in app.spaces or []:
                key = (s.address or "").strip().lower()
                if key in mailbox_at:
                    raise ValueError(
                        f"mail spaces {mailbox_at[key]!r} and {s.id!r} share the address "
                        f"{s.address!r}; give each mailbox and each list its own address"
                    )
                mailbox_at[key] = s.id
        for a in self.actors:
            for sid, setting in (a.vca.spaces if a.vca else {}).items():
                if sid not in comm or a.id not in comm[sid][1].members:
                    raise ValueError(
                        f"actor {a.id!r} sets {sid!r} to {setting!r}, a comm space they are not a member of"
                    )
                if setting == "watching" and (comm[sid][0] != "chat" or comm[sid][1].kind != "channel"):
                    raise ValueError(f"actor {a.id!r} watches {sid!r}, which is not a chat channel")
        self._check_targets(comm)
        fired = [e.id for e in self.environment.events] + [m.id for a in self.actors if a.vca for m in a.vca.moves]
        if len(fired) != len(set(fired)):
            raise ValueError(f"duplicate event/move id(s): {sorted({i for i in fired if fired.count(i) > 1})}")
        for step in self.goldPath:
            if step.actor not in known:
                raise ValueError(f"gold step {step.n} actor {step.actor!r} is not a played actor or the agent")
        ids = [c.id for c in self.checks]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate check ids: {sorted({i for i in ids if ids.count(i) > 1})}")
        check_ids = set(ids)
        if self.goldExecution is not None:
            adaptive = {a.id for a in self.actors if a.vca and a.vca.kind == "adaptive"}
            for leaf in self.goldExecution.leaves:
                if set(leaf.expected.failedChecks) - check_ids:
                    raise ValueError(
                        f"goldExecution leaf {leaf.id!r} has unknown failedChecks: "
                        f"{sorted(set(leaf.expected.failedChecks) - check_ids)}"
                    )
                if set(leaf.coworkers) - adaptive:
                    raise ValueError(
                        f"goldExecution leaf {leaf.id!r} names coworker(s) that are not adaptive: "
                        f"{sorted(set(leaf.coworkers) - adaptive)}"
                    )
            live = self.goldExecution.liveGold
            if live is not None and set(live.gates) - check_ids:
                raise ValueError(f"goldExecution.liveGold has unknown gate(s): {sorted(set(live.gates) - check_ids)}")
        for c in self.checks:
            for ref in [r for reason in c.fairBecause for r in reason.refs] + [e.ref for e in c.evidence]:
                err = self.resolve_ref(ref)
                if err:
                    raise ValueError(f"check {c.id!r}: {err}")
            for reason in c.fairBecause:
                for ref in reason.refs:
                    person = ref[len("person:") :].split("/", 1)[0] if ref.startswith("person:") else None
                    if person in played and not self.agent_can_reach(person):
                        raise ValueError(f"check {c.id!r}: {ref!r} names a coworker the agent shares no space with")
        return self
