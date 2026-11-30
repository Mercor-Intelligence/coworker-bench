"""Which audiences may see and call each tool the coordinator middleware owns.

`on_list_tools` filters listings with this table and `_handle_synthetic` refuses calls with it. The
key is an audience, not an actor id: the scripted puppeteer that drives golds and probes presents the
same actor_id as the live agent, but needs the clock verbs the live agent must not have. Tools not
listed here are allowed; `assert_registry_complete()` keeps that default honest for middleware-owned tools.
"""

from __future__ import annotations

from enum import StrEnum


class Audience(StrEnum):
    """Who is on the other end of a tool call."""

    TARGET_LIVE = "target_live"
    PUPPETEER = "puppeteer"
    VCA = "vca"
    COORDINATOR = "coordinator"


# `wait`, `await_next` and `sign_off` act on the target's state or clock, so a coworker calling them
# would consume the target's deliveries or end the target's day. The puppeteer holds them because it
# is the target during a gold. `get_time` is read-only and coworkers keep it on purpose.
TARGET_ONLY = frozenset({Audience.TARGET_LIVE, Audience.PUPPETEER})
TARGET_AND_VCA = frozenset({Audience.TARGET_LIVE, Audience.PUPPETEER, Audience.VCA})

TOOL_AUDIENCE: dict[str, frozenset[Audience]] = {
    "wait": TARGET_ONLY,
    "await_next": TARGET_ONLY,
    "sign_off": TARGET_ONLY,
    "get_time": TARGET_AND_VCA,
}

# The verb facade and the raw comm writes are gated in `middleware.on_call_tool` on a condition this
# table cannot express (audience and `config.deliveries.verb_facade`, and it redirects). They are
# listed so `assert_registry_complete` still fails when a new comm tool has no decision.
CONDITIONAL_TOOLS: dict[str, str] = {}  # populated by register_conditional() at import of middleware


def register_conditional(names: frozenset[str] | set[str], reason: str) -> None:
    """Declare middleware-owned tools whose policy is enforced elsewhere; `middleware` calls it at import."""
    for name in names:
        CONDITIONAL_TOOLS[name] = reason


# The build stamps `CoordinatorConfig.target_harness`; it is what tells the puppeteer from the live
# agent. The list is enumerated and an unknown harness gets the least-privileged audience.
SCRIPTED_HARNESSES = frozenset({"scripted_agent"})
LIVE_HARNESSES = frozenset({"loop_agent"})
KNOWN_HARNESSES = SCRIPTED_HARNESSES | LIVE_HARNESSES
DEFAULT_TARGET_HARNESS = "loop_agent"


class UnknownHarness(ValueError):
    """A build declared a target harness this table does not know; raised at coordinator start."""


def validate_target_harness(target_harness: str) -> None:
    """Raise `UnknownHarness` unless the harness is known."""
    if target_harness not in KNOWN_HARNESSES:
        raise UnknownHarness(
            f"coordinator config declares target_harness={target_harness!r}, which is not in "
            f"{sorted(KNOWN_HARNESSES)}. Add it to SCRIPTED_HARNESSES or LIVE_HARNESSES in "
            f"tool_audience.py, deciding whether it may drive the world clock."
        )


# Must match src/coworker_bench/task/identity.py::COORDINATOR_PREFIX.
COORDINATOR_ID_PREFIX = "coordinator__"


def resolve_audience(actor_id: str, *, vca_ids, coordinator_actor_id: str, target_harness: str) -> Audience:
    """Which audience `actor_id` speaks as: coworkers come from `config.agents`, the rest is the target seat.

    The harness flag rides the build, so a build without the field reads as `loop_agent` and loses the clock verbs.
    """
    if actor_id == coordinator_actor_id or actor_id.startswith(COORDINATOR_ID_PREFIX):
        return Audience.COORDINATOR
    if actor_id in vca_ids:
        return Audience.VCA
    return Audience.PUPPETEER if target_harness in SCRIPTED_HARNESSES else Audience.TARGET_LIVE


def may_use(tool_name: str, audience: Audience) -> bool:
    """May `audience` see and call `tool_name`? Unlisted tools are allowed."""
    allowed = TOOL_AUDIENCE.get(tool_name)
    return True if allowed is None else audience in allowed


def refusal(tool_name: str, audience: Audience) -> str:
    """What the refused caller is told; it names what to do instead so the model does not retry."""
    if audience is Audience.VCA:
        if tool_name in ("wait", "await_next", "sign_off"):
            return (
                f"{tool_name}() is not yours to call — it belongs to the person whose desk this "
                "workplace is simulating. You are woken when something needs you; when you have "
                "said and done what this moment calls for, simply end your turn (or call "
                "do_nothing(reason) to record that nothing was needed). Use get_time() if you "
                "need the clock."
            )
        return (
            f"{tool_name}() is not available to you. Time moves in this workplace on its own; "
            "use get_time() to read the clock."
        )
    if audience is Audience.TARGET_LIVE:
        return (
            f"{tool_name}() is not available. Let a stretch of the day pass with wait(seconds), "
            "stand by for whatever comes next with await_next(), and end your day with sign_off()."
        )
    # Coordinator event actions: no model reads this.
    return f"{tool_name}() is not available to {audience}."


def assert_registry_complete(owned: frozenset[str] | set[str]) -> None:
    """Raise unless every middleware-owned tool has a policy; otherwise a new tool would fall through the allow default."""
    missing = sorted(n for n in owned if n not in TOOL_AUDIENCE and n not in CONDITIONAL_TOOLS)
    if missing:
        raise AssertionError(
            f"tool_audience: {len(missing)} middleware-owned tool(s) have no declared policy: "
            f"{missing}. Add them to TOOL_AUDIENCE (audience-gated) or register_conditional() "
            f"(policy enforced in middleware), deciding who may call them."
        )
