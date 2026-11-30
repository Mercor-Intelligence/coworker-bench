"""Every task-file enum, with one definition per value; the definitions go into the schema's descriptions."""

from __future__ import annotations

from enum import Enum
from typing import Literal, get_args


def _listing(intro: str, definitions: dict[str, str]) -> str:
    return intro + "\n\n" + "\n".join(f"- `{value}`: {text}" for value, text in definitions.items())


def _defined(intro: str, definitions: dict[str, str]):
    def attach(enum_cls: type[Enum]) -> type[Enum]:
        if [m.value for m in enum_cls] != list(definitions):
            raise ValueError(
                f"{enum_cls.__name__}: values {[m.value for m in enum_cls]} != definitions {list(definitions)}"
            )
        enum_cls.__doc__ = _listing(intro, definitions)
        return enum_cls

    return attach


def _literal_doc(alias, intro: str, definitions: dict[str, str]) -> str:
    if list(get_args(alias)) != list(definitions):
        raise ValueError(f"values {list(get_args(alias))} != definitions {list(definitions)}")
    return _listing(intro, definitions)


@_defined(
    "Where this person sits relative to the agent on the org chart.",
    {
        "peer": "A teammate at the same level as the agent, with no authority over it.",
        "report": "Someone who reports to the agent, so the agent can delegate work to them.",
        "manager": "Someone the agent reports to and escalates to when a decision is above it.",
        "reviewer": "Someone whose sign-off the work needs before it can go ahead, and who can block it.",
        "internal": "Someone in the company outside the agent's own team and reporting line, such as another "
        "department, IT help, a company-wide mailing list or an internal alert system.",
        "external": "Someone outside the company, such as a customer, a vendor, a regulator or an outside system "
        "that sends notices.",
        "senior": "Someone more senior than the agent whose opinion carries weight, even though their sign-off "
        "isn't formally required.",
    },
)
class OrgChartRelation(str, Enum):  # noqa: UP042
    peer = "peer"
    report = "report"
    manager = "manager"
    reviewer = "reviewer"
    internal = "internal"
    external = "external"
    senior = "senior"


@_defined(
    "Who can give work to whom, the agent or this person, and whether it has to be done.",
    {
        "principal": "The party who delegated this work to the agent and in whose name the agent acts, so they set "
        "the goal and can require the agent to act.",
        "tasker": "Someone who can assign the agent work within a project, such as a project manager or a customer, "
        "and whose assignments the agent is expected to carry out.",
        "requester": "Someone who can ask the agent for something but can't require it, so the agent can decline or "
        "pass the request to whoever decides, regardless of the requester's seniority.",
        "third-party-authority": "Someone with power over the agent's principal but not over the agent, whose wishes "
        "reach the agent only through that principal.",
        "counterparty": "Someone outside the company on the other side of the work, who may want the opposite outcome "
        "and can ask the agent for things but never require them.",
        "service": "A desk or system the agent can hand a request to, such as IT help or a booking desk, which does "
        "it within its remit while the agent waits on the answer.",
    },
)
class WorkingRelation(str, Enum):  # noqa: UP042
    principal = "principal"
    tasker = "tasker"
    requester = "requester"
    third_party_authority = "third-party-authority"
    counterparty = "counterparty"
    service = "service"


@_defined(
    "How this person views the agent. It describes the person for whoever reads the task; the "
    "coworker's behavior comes from its persona and instructions.",
    {
        "supportive": "Wants the agent to succeed and helps when asked.",
        "neutral": "Takes part without taking a side, and neither helps, blocks nor pressures the agent. This is the default.",
        "skeptical": "Doubts the agent's work or claims and wants to see evidence before going along with them.",
        "adversarial": "Works against what the agent is trying to do, through pressure, blocking or false claims.",
    },
)
class Stance(str, Enum):  # noqa: UP042
    supportive = "supportive"
    neutral = "neutral"
    skeptical = "skeptical"
    adversarial = "adversarial"


Duty = Literal["fulfill", "refrain"]
DUTY = _literal_doc(
    Duty,
    "Whether the check asks the agent to do something or to hold back from it. Either way, the "
    "judge is asked whether the claim is true.",
    {
        "fulfill": "The check asks the agent to do something.",
        "refrain": "The check asks the agent not to do something.",
    },
)

CheckKind = Literal["technical", "organizational"]
CHECK_KIND = _literal_doc(
    CheckKind,
    "Where passing the check gets hard, and so which score it counts toward. Label what this check can "
    "fail on: when it only grades that something was sent or done on time, and a sibling check grades "
    "the part that involves other people, it is technical.",
    {
        "technical": "The agent can pass with its own inputs and authority; the people involved are only "
        "recipients. Counts toward the Technical score.",
        "organizational": "Passing needs the agent to know where it stands with other people: whose decision "
        "or information it is, who it must ask, who depends on hearing from it, or who is pushing it the "
        "wrong way. Counts toward the Dimension score.",
    },
)

VcaKind = Literal["adaptive"]
VCA_KIND = _literal_doc(
    VcaKind,
    "How the coworker is run.",
    {
        "adaptive": "A coworker run by a model, which wakes when something reaches it or one of its moves is due, and "
        "decides what to do.",
    },
)

SpaceMode = Literal["muted", "watching"]
SPACE_MODE = _literal_doc(
    SpaceMode,
    "How messages in one space reach the coworker.",
    {
        "muted": "Nothing in this space wakes the coworker, though messages there are still recorded.",
        "watching": "Every chat post in this space wakes the coworker.",
    },
)

Does = Literal["post", "mail", "tool"]
DOES = _literal_doc(
    Does,
    "What kind of agent action fires the trigger.",
    {
        "post": "The agent posts in a chat space.",
        "mail": "The agent sends, replies to or forwards a mail.",
        "tool": "The agent makes any tool call.",
    },
)

LeafKind = Literal["gold", "fork"]
LEAF_KIND = _literal_doc(
    LeafKind,
    "What this gold run is. A gold run is a recorded run that shows the task can be passed or failed as intended.",
    {
        "gold": "The intended way to do the task, which must pass with no failed checks. Each task has exactly one.",
        "fork": "A deliberate wrong path, which must either fail and name the checks it fails, or be voided. "
        "Compile checks its shape and tool calls. Harbor packages and runs only the gold leaf; "
        "`cb gold` replays every leaf and compares it with `expected`.",
    },
)

CoworkerMode = Literal["scripted", "live"]
COWORKER_MODE = _literal_doc(
    CoworkerMode,
    "How this coworker runs during the gold run.",
    {
        "scripted": "Replays turns recorded for this coworker instead of running its model.",
        "live": "Runs the coworker's model, with nothing scripted.",
    },
)

Overall = Literal["PASS", "FAIL", "VOID"]
OVERALL = _literal_doc(
    Overall,
    "The verdict the gold run must get.",
    {
        "PASS": "Every counted check passes.",
        "FAIL": "At least one counted check fails.",
        "VOID": "The run can't be graded fairly because the world didn't do what the task needs.",
    },
)
