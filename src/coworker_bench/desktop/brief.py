"""The person's brief: the agent's instructions, as written to whoever holds the seat.

The agent and the person at the desktop read the same sections. The only edits make the text true
of a person: what they are, where their tools are, how the day ends.
"""

from __future__ import annotations

import re

# (heading, agent text, person text)
PERSON_EDITS = (
    (
        "Who you are",
        "You are an AI agent that holds a role inside an organization.",
        "You hold a role inside an organization.",
    ),
    ("Who you are", " You work alongside human colleagues who know you are an agent, not a person.", ""),
    ("Access", "what you have is in your tool list", "what you have is on your laptop"),
    ("Starting", "you begin with no context beyond this message", "you begin with no context beyond these papers"),
    (
        "Finishing",
        "post a short summary and call `sign_off`. It ends your participation",
        "post a short summary and press **End my day**. It ends your day",
    ),
)


def sections(text: str) -> list[dict]:
    """The `## Heading` blocks in order as [{heading, body}]; text before the first heading has an empty heading."""
    preamble, *blocks = re.split(r"(?m)^## ", text or "")
    out: list[dict] = [{"heading": "", "body": preamble.strip()}] if preamble.strip() else []
    for block in blocks:
        heading, _, body = block.partition("\n")
        out.append({"heading": heading.strip(), "body": body.strip()})
    return out


def for_person(instructions: str) -> list[dict]:
    out = []
    for section in sections(instructions):
        body = section["body"]
        for heading, agent, person in PERSON_EDITS:
            if heading == section["heading"]:
                body = body.replace(agent, person)
        out.append({"heading": section["heading"], "body": body.strip()})
    return out


def as_markdown(brief: list[dict]) -> str:
    """The person's brief as one text."""
    return "\n\n".join(f"## {s['heading']}\n{s['body']}" if s["heading"] else s["body"] for s in brief)
