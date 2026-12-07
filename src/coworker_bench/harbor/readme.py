"""The package README: the task's scenario, written for a reader.

The scenario is one string of bracketed sections (`[Crux]`, `[Summary]`, `[Justification]`,
`[Right path]`) that names people by actor id in angle brackets. The README is that text with the
ids replaced by names and each section under its own heading; the `Principle:` line that closes the
justification becomes a section of its own."""

from __future__ import annotations

import re
from typing import Any

SECTION = re.compile(r"\n?\s*\[([A-Za-z ]+)\]\s*")
ACTOR_REF = re.compile(r"<([a-z0-9_]+)>")
PRINCIPLE = "\nPrinciple:"


def scenario_readme(manifest: dict[str, Any]) -> str:
    names = {actor["id"]: actor["name"] for actor in manifest.get("actors", [])}
    target = manifest.get("targetAgent", {})
    if target.get("id") and target.get("name"):
        names[target["id"]] = target["name"]
    scenario = ACTOR_REF.sub(lambda m: names.get(m.group(1), m.group(0)), manifest.get("scenario") or "")
    parts = SECTION.split(scenario)
    if len(parts) == 1:
        return f"# {manifest.get('title') or manifest.get('id')}\n\n{scenario.strip()}\n"
    sections: list[tuple[str, str]] = []
    for name, text in zip(parts[1::2], parts[2::2], strict=True):
        text = text.strip()
        if name == "Justification" and PRINCIPLE in text:
            text, principle = text.split(PRINCIPLE, 1)
            sections += [(name, text.strip()), ("Principle", principle.strip())]
        else:
            sections.append((name, text))
    body = "".join(f"## {name}\n\n{text}\n\n" for name, text in sections)
    return f"# {manifest.get('title') or manifest.get('id')}\n\n{body}".rstrip() + "\n"
