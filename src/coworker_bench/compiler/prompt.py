"""targetAgent → initial_messages.json: the agent's opening turns.

With `targetAgent.agentInstructions` the agent gets that text alone as one user turn. Otherwise the system turn
is `targetAgent.systemPrompt` and the user turn is a generated kick-start.
"""

from __future__ import annotations

# One definition of where the seat is: `check/manifest.py` matches this string against the rendered messages
# to decide whether a prompt promises a seat.
from coworker_bench.compiler.seat import SEAT_DIR
from coworker_bench.task.identity import TA_ID, address_for, display_for

SEAT_PATH = f"/filesystem/{SEAT_DIR}/"
SEAT_FIELD = f"Seat folder:     {SEAT_PATH}"


def _occ_label(occ) -> str:
    return occ.label if hasattr(occ, "label") else str(occ)


def fs_surface_lines(task, actor_id: str) -> str:
    """What this actor can see of the filesystem, phrased for a prompt. Mirrors fs_tenancy.build_fs_tenancy so
    what an actor is told matches what the mount table enforces."""
    from coworker_bench.compiler.fs_tenancy import (
        _filesystem_spaces,
        _is_member,
        _space_prefix,
    )

    parts: list[str] = []
    for s in _filesystem_spaces(task):
        if s.kind != "shared" or not _is_member(actor_id, s):
            continue
        others = [display_for(task, m) for m in (s.members or []) if m != actor_id]
        who = "you" if not others else "you, " + ", ".join(others)
        label = "the shared team drive" if _space_prefix(s) == "/filesystem" else f"a shared space ({s.id})"
        parts.append(f"{_space_prefix(s)} — {label} ({who})")
    parts.append("/home — your private workspace (no one else can see it)")
    surface = "Files: " + "; ".join(parts) + "."
    surface += (
        " Files outside the spaces you're a member of are not visible to you, and coworkers"
        " cannot see files outside the spaces they share with you."
    )
    return surface


def build_kick_start(task) -> str:
    """Identity, address and position only; never what the work is."""
    role = _occ_label(task.targetAgent.occupation)
    # Fields rather than "You are <name>": the system prompt says the agent is not a person, and a provisioning
    # record claims nothing beyond a position and an account.
    parts = [
        "Kick-start",
        "",
        f"Position:        {role}",
        f"Identity:        {display_for(task, TA_ID)} <{address_for(task, TA_ID)}>",
        SEAT_FIELD,
    ]
    return "\n".join(parts)


def build_initial_messages(task) -> list:
    """The agent's opening turns: its instructions alone as a user turn when the task has them, else the
    task's system prompt and the kick-start that provisions it."""
    if task.targetAgent.agentInstructions is not None:
        return [{"role": "user", "content": task.targetAgent.agentInstructions}]
    return [
        {"role": "system", "content": task.targetAgent.systemPrompt},
        {"role": "user", "content": build_kick_start(task)},
    ]
