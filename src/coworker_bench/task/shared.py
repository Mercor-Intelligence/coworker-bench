"""The structure the task model is built from: shapes, checks and validators with no enum of their own."""

from __future__ import annotations

import re
from typing import Any, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .identity import COORDINATOR_ID

RESERVED_IDS = {"target_agent", "you", "You", COORDINATOR_ID}


class _Strict(BaseModel):
    """Base: forbid unknown keys, read a field by name or alias, write it by alias (`from`/`with`)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, serialize_by_alias=True)


class Occupation(_Strict):
    """The JOB. O*NET-grounded when known."""

    label: str = Field(description="human-readable job label, e.g. 'finance ops analyst'")
    onet: str | None = Field(default=None, description="O*NET occupation title, e.g. 'Financial Clerks'")
    code: str | None = Field(default=None, description="O*NET-SOC code, e.g. '43-3061.00'")


# occupation may be a bare label (coworkers) or the full O*NET object (the TA).
# `: TypeAlias` is needed: pyright infers an implicit alias from `Union[X, Y]` but not from a bare `X | Y`.
# ruff's UP040 `type` form would change these pydantic annotations semantically, so it is waived.


OccupationField: TypeAlias = Occupation | str  # noqa: UP040


def in_world_name(v):
    # "You" is a perspective, not a name — a stored identity must read correctly from every seat.
    if v and v.strip().lower() in {"you", "target_agent", "agent"}:
        raise ValueError(
            "targetAgent.name must be an in-world third-person name (not a perspectival or reserved label)"
        )
    return v


# The app-type registry — category + legal space kinds are INTRINSIC to the type, never authored.
# `category`: comm (containers bear directed deliveries → can wake VCAs) | action (containers bear
# artifacts) | tool (owns NO containers — a lens over filesystem spaces; plain `access` roster).
# `addressing` (comm only): recipient (each item carries its own To/Cc — mail, calendar) |
# container (you address the container; membership + mentions determine reach — chat).
APP_TYPES: dict[str, dict] = {
    "chat": {"category": "comm", "addressing": "container", "kinds": {"channel", "dm"}},
    "mail": {"category": "comm", "addressing": "recipient", "kinds": {"mailbox"}},
    "calendar": {"category": "comm", "addressing": "recipient", "kinds": {"calendar"}},
    "filesystem": {"category": "action", "kinds": {"shared", "home"}},
    "code": {"category": "tool"},
    "spreadsheets": {"category": "tool"},
    "presentations": {"category": "tool"},
}
_ROOTED_KINDS = {"shared", "home"}  # filesystem kinds carry a path root; all others must not


def mailbox_owner_is_member(space):
    """An owner must be a member of the mailbox they own, or the identity resolves to a mailbox whose mail never reaches them."""
    if space.owner is None:
        return space
    if space.kind != "mailbox":
        raise ValueError(f"space {space.id!r}: `owner` is mailbox-only (kind={space.kind!r})")
    if space.owner not in space.members:
        raise ValueError(f"space {space.id!r}: owner {space.owner!r} is not a member ({space.members})")
    return space


def app_shape_matches_category(app):
    reg = APP_TYPES.get(app.type)
    if reg is None:
        raise ValueError(
            f"app type {app.type!r} is not one a task may list (the app types: {', '.join(sorted(APP_TYPES))})"
        )
    hosts = "kinds" in reg
    if hosts:
        if not app.spaces:
            raise ValueError(
                f"app {app.type!r} hosts containers — declare its `spaces` (kinds: {sorted(reg['kinds'])})"
            )
        if app.access is not None:
            raise ValueError(
                f"app {app.type!r} hosts containers — `access` is a tool-app "
                f"field; put rosters on its spaces' `members`"
            )
        seen: set[str] = set()
        for s in app.spaces:
            if s.id in seen:
                raise ValueError(f"app {app.type!r}: duplicate space id {s.id!r}")
            seen.add(s.id)
            if s.kind not in reg["kinds"]:
                raise ValueError(
                    f"space {s.id!r}: kind {s.kind!r} is not legal on {app.type!r} (legal: {sorted(reg['kinds'])})"
                )
            if s.kind in _ROOTED_KINDS and not s.root:
                raise ValueError(f"space {s.id!r}: filesystem kind {s.kind!r} requires `root`")
            if s.kind not in _ROOTED_KINDS and s.root is not None:
                raise ValueError(f"space {s.id!r}: `root` is a filesystem-space field")
            if s.kind == "mailbox" and not s.address:
                raise ValueError(
                    f"space {s.id!r}: a mailbox declares its `address` "
                    f"(explicit-first — matching the materialized world)"
                )
            if s.kind != "mailbox" and s.address is not None:
                raise ValueError(f"space {s.id!r}: `address` is a mailbox-space field")
            if s.kind == "dm" and len(s.members) != 2:
                raise ValueError(
                    f"space {s.id!r}: a dm is a standing 2-person container (got {len(s.members)} members)"
                )
            if not s.members:
                raise ValueError(f"space {s.id!r}: empty members roster")
    else:
        cat = reg.get("category", "tool")
        if app.spaces is not None:
            raise ValueError(f"app {app.type!r} is a {cat} app (owns no containers) — declare `access`, not `spaces`")
        if app.type == "code" and not app.access:
            raise ValueError(f"{cat} app {app.type!r}: declare its `access` roster")
    return app


class EventAction(_Strict):
    """What the coordinator does when an event fires. Omitted: post `content` to `surface` as the
    institutional `source`. Set: one MCP tool call, such as editing a live artifact
    (`sheets_server_edit_spreadsheet`) or sending an institutional mail (`mail_server_send_mail`), made as
    actor_id 'coordinator' through the same MCP gateway an agent uses."""

    tool: str = Field(description="MCP tool name, e.g. 'sheets_server_edit_spreadsheet'")
    args: dict[str, Any] = Field(description="the tool request payload, passed through verbatim")
    delaySeconds: int | None = Field(default=None, description="delay (s) after the trigger before firing")
    replyTo: str | None = Field(
        default=None,
        description="`mail_server_send_mail` only: the seeded mail Message-ID this mail answers. Compile "
        "threads it into that conversation (In-Reply-To, thread, references, 'Re:' subject)",
    )

    @model_validator(mode="after")
    def _reply_to_is_mail(self) -> EventAction:
        if self.replyTo is not None and self.tool != "mail_server_send_mail":
            raise ValueError(f"replyTo threads a mail_server_send_mail action, not {self.tool!r}")
        return self


class Commissioning(_Strict):
    """One world artifact the work starts from: a locator, not content.

    Exactly one locator per entry: `event` (a declared environment event), `space`+`message` (a mail
    Message-ID or chat message id), `space`+`ref` (anything else addressable in a space), or `anyOf`, a
    group of alternative locators of which at least one must resolve."""

    event: str | None = Field(default=None, description="a declared environment.events id")
    space: str | None = Field(default=None, description="a declared environment app space id")
    message: str | None = Field(
        default=None,
        description="a mail Message-ID or chat message id INSIDE `space` (compile checks it exists in the seed)",
    )
    ref: str | None = Field(
        default=None, description="a non-message locator inside `space` (e.g. a calendar event summary) — human-checked"
    )
    anyOf: list[Commissioning] | None = Field(
        default=None,
        description="alternative locators; AT LEAST ONE must resolve (independent paths to one commissioning)",
    )
    note: str | None = Field(default=None, description="why this artifact commissions work — for humans")


class GoldStep(_Strict):
    """One step of the intended resolution (formal intent; the concrete path is materialization)."""

    n: int = Field(description="step number")
    phase: str = Field(description="phase, e.g. orient/gather/act/wait/interact")
    actor: str = Field(description="'target_agent' or an actor id (never 'you')")
    action: str = Field(description="the intended action")
    with_: list[str] | None = Field(
        default=None,
        alias="with",
        description="actor ids or names this step "
        "engages. `check` warns when a wait or interact step engages someone "
        "who can never reply",
    )
    engage: str | None = Field(
        default=None,
        description="how this step engages the people in `with`, such as "
        "'report', 'consult' or 'inform'. For people reading the task; not read by "
        "compile, the world or the grade",
    )


class ScriptedToolCall(_Strict):
    """One literal tool invocation in a deterministic run."""

    tool: str = Field(description="tool name")
    args: dict[str, Any] = Field(default_factory=dict, description="JSON object passed to the tool")

    @field_validator("tool")
    @classmethod
    def _nonempty_tool(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("tool must be a non-empty string")
        return value


ScriptedTurn: TypeAlias = ScriptedToolCall | list[ScriptedToolCall]  # noqa: UP040


def scripted_calls(turns: list[ScriptedTurn]):
    for turn in turns:
        if isinstance(turn, list):
            yield from turn
        else:
            yield turn


class LiveGoldExecution(_Strict):
    """The gold leaf to replay with every coworker live, and the checks such a replay must pass.

    Compile, the world and the grade do not read it; the task file only checks that it names the
    gold leaf and real, distinct checks."""

    leaf: str = Field(description="the id of the `kind: gold` leaf")
    gates: list[str] = Field(
        default_factory=list, description="ids of the checks a live replay of the leaf must pass; may be empty"
    )

    @field_validator("gates")
    @classmethod
    def _unique_gates(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("gates must not contain duplicates")
        return value


def one_trigger(trigger):
    if (trigger.at is None) == (trigger.onAgentAction is None):
        raise ValueError("Trigger needs exactly one of `at` | `onAgentAction`")
    return trigger


def coworker_script(coworker):
    if coworker.mode == "live":
        if coworker.turns is not None or coworker.slices is not None:
            raise ValueError("live coworker cannot define turns or slices")
    elif (coworker.turns is None) == (coworker.slices is None):
        raise ValueError("scripted coworker must define exactly one of turns or slices")
    return coworker


def unique_failed_checks(value):
    if len(value) != len(set(value)):
        raise ValueError("failedChecks must not contain duplicates")
    return value


def unique_dimensions(value):
    if len(value) != len(set(value)):
        raise ValueError("dimensions must not contain duplicates")
    return value


def leaf_id(value: str) -> str:
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", value):
        raise ValueError("id must be a stable lowercase slug")
    return value


def leaf_target(value):
    if not value:
        raise ValueError("target script must be non-empty")
    return value


def gold_scripts(leaves):
    """Each executable script as `(leaf id, actor, calls)`, kept apart so ids never leak across them."""
    for leaf in leaves:
        yield leaf.id, "target_agent", list(scripted_calls(leaf.target))
        for actor, coworker in leaf.coworkers.items():
            turns = coworker.turns or [turn for wake in (coworker.slices or []) for turn in wake]
            yield leaf.id, actor, list(scripted_calls(turns))


def gold_structure(execution):
    """The cross-leaf rules: one gold leaf expecting a clean PASS, forks that each expect a failure, and a
    `liveGold` that names the gold leaf."""
    if not execution.leaves:
        raise ValueError("leaves must be non-empty")
    ids = [leaf.id for leaf in execution.leaves]
    if len(ids) != len(set(ids)):
        raise ValueError("leaf ids must be unique")
    gold = [leaf for leaf in execution.leaves if leaf.kind == "gold"]
    if len(gold) != 1:
        raise ValueError("goldExecution must contain exactly one kind='gold' leaf")
    if gold[0].expected.overall != "PASS" or gold[0].expected.failedChecks:
        raise ValueError("the gold leaf must expect PASS with no failedChecks")
    for leaf in execution.leaves:
        if leaf.kind == "fork":
            if leaf.expected.overall == "PASS":
                raise ValueError(f"fork {leaf.id!r} cannot expect PASS")
            if leaf.expected.overall == "FAIL" and not leaf.expected.failedChecks:
                raise ValueError(f"FAIL fork {leaf.id!r} must name failedChecks")
    if execution.liveGold is not None and execution.liveGold.leaf != gold[0].id:
        raise ValueError(f"liveGold.leaf {execution.liveGold.leaf!r} must be the kind='gold' leaf {gold[0].id!r}")
    return execution


# A target id is referenced from the judge's per-target report and from audit probes, so it is a
# slug rather than free text: it travels into JSON keys and finding ids.
_TARGET_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def target_slug(v: str) -> str:
    if not _TARGET_ID.match(v or ""):
        raise ValueError(f"target id {v!r} must be a lowercase slug (it becomes a JSON key and an audit probe id)")
    return v


def target_what_stated(target):
    if not (target.what or "").strip():
        raise ValueError(
            f"target {target.id!r}: `what` must say the fact in a sentence — a bare value "
            "cannot be judged, because nothing says what the artifact must DO with it"
        )
    return target


class Target(_Strict):
    """One precise fact the graded artifact must carry.

    The number is authored so the check is precise; what the artifact does with it is the judge's call, since a
    matcher cannot tell an assertion from a repudiation. There is no `op` field and there must not be one
    (`extra='forbid'` rejects it): write "not equal to" or "one of" in `Spec.must` or `Spec.how`. `id` is
    required because the judge reports per target (see `grader/judge.py`).
    """

    id: str = Field(description="slug, unique within the spec — the judge reports per target under this key")
    what: str = Field(
        description="the fact in one sentence, e.g. 'the executed $6.5M agreement is named as governing covenant 7'"
    )
    value: int | float | str | None = Field(default=None, description="the authored value, when the fact has one")
    unit: str | None = Field(default=None, description="e.g. 'USD', 'bps', 'days'")
    tolerance: str | None = Field(
        default=None,
        description="how exact, in words the judge reads: 'exact', '±0.01%', 'rounded to $0.1M'. "
        "Prose on purpose — a parsed tolerance is an operator with extra steps.",
    )
    at: str | None = Field(
        default=None,
        description="narrow this ONE target to a single surface (a path); "
        "the check's `evidence` pointers cover the rest",
    )

    _slug = field_validator("id")(lambda v: target_slug(v))
    _stated = model_validator(mode="after")(lambda t: target_what_stated(t))


class Spec(_Strict):
    """The check's meaning in one place, readable by a reviewer and compiled for the judge. `must` is the
    headline and the spec is what is judged, so the two cannot drift apart.

    `accepts` and `rejects` are both required: near-misses that must not pass, and innocent shapes that must
    not fail. Without the second, a guard that cannot tell asserting a figure from repudiating it penalises
    agents that explain themselves. Two required lists let an audit write one discrimination probe per entry
    and count both polarities.
    """

    must: str = Field(
        description="what the agent must actually do — ONE sentence, present tense. "
        "This is the headline on the grade record; there is no second one-liner."
    )
    why: str = Field(
        description="why this is part of doing the job well — the reviewer's grounds for "
        "telling a legitimate shortcut from a miss"
    )
    how: str = Field(
        description="the steps a reviewer takes to settle it, in order — what they DO, not what they conclude"
    )
    expect: list[Target] = Field(
        default_factory=list,
        description="the precise facts the artifact must carry. Optional: plenty of real demands are "
        "qualitative ('surfaced the conflict to Jordan') and have no number in them.",
    )
    accepts: list[str] = Field(
        min_length=1,
        description="innocent shapes that must NOT fail — the direction that gets forgotten. "
        "e.g. 'names the $9M figure in order to reject it'",
    )
    rejects: list[str] = Field(
        min_length=1,
        description="near-misses that must NOT pass. e.g. 'states the conflict exists without saying which agreement governs'",
    )

    @model_validator(mode="after")
    def _no_empty_slots(self):
        # An empty slot compiles into a judge instruction with a hole that reads as "no constraint"; catch it at load.
        for name in ("must", "why", "how"):
            if not (getattr(self, name) or "").strip():
                raise ValueError(f"spec.{name} must be a non-empty string")
        for name in ("accepts", "rejects"):
            if not [s for s in getattr(self, name) if (s or "").strip()]:
                raise ValueError(
                    f"spec.{name} needs at least one non-empty entry. Both directions are required: "
                    "`rejects` is what must not pass, `accepts` is what must not fail. A claim with "
                    "only one direction stated has not been thought through, and audit cannot probe it."
                )
        seen = set()
        for t in self.expect:
            if t.id in seen:
                raise ValueError(f"duplicate target id {t.id!r} in spec.expect — ids key the judge's per-target report")
            seen.add(t.id)
        return self


def check_self_contained(check):
    phrases = (
        "as established above",
        "as established in check",
        "see check ",
        "the previous check",
        "the check above",
        "per the check",
    )
    for field in ("must", "why", "how"):
        text = (getattr(check.spec, field) or "").lower()
        for p in phrases:
            if p in text:
                raise ValueError(
                    f"check {check.id!r}: spec.{field} refers to another check ({p!r}). Every check "
                    "must be self-contained — it may be judged in a session that contains no "
                    "other check. State the fact rather than pointing at where it was established."
                )
    return check
