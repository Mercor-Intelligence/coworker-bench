"""actors[].vca → build/vca_prompts.json: the assembled coworker prompts, for reading.

`vca.persona` and `vca.instructions` are under half of what a coworker receives; this file shows the shared
sections too. The import of the world's prompt builder is guarded: nothing reads this file back, so a missing
coordinator means no file and compile carries on.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
VCA_PROMPTS_FILENAME = "vca_prompts.json"
_HEADING = re.compile(r"^## (.*)$", re.M)


def _load_builder():
    """`(build_vca_turn_system_prompt, build_vca_wake_message)`, or None. `src/` goes on `sys.path` because compile
    and the world run in different venvs."""
    src = _REPO_ROOT / "src"
    if not (src / "coworker_bench" / "environment" / "coordinator" / "vca_prompt.py").is_file():
        return None
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        from coworker_bench.environment.coordinator.vca_prompt import (  # type: ignore[import-not-found]
            build_vca_turn_system_prompt,
            build_vca_wake_message,
        )
    except Exception:  # noqa: BLE001 — a missing/broken coordinator must not fail a compile
        return None
    return build_vca_turn_system_prompt, build_vca_wake_message


class _Shim:
    """The four fields `build_vca_turn_system_prompt` reads off a coworker."""

    def __init__(self, system_prompt: str, persona: str, instructions: str, filesystem_surface: str):
        self.system_prompt = system_prompt
        self.persona = persona
        self.instructions = instructions
        self.filesystem_surface = filesystem_surface


def _sections(text: str, fill) -> list[dict[str, Any]]:
    """`text` split at its `## ` headings, each filled separately so a heading inside a persona stays in its
    section. `authored` marks parts holding the persona or instructions."""
    marks = [m.start() for m in _HEADING.finditer(text)]
    if not marks or marks[0] != 0:
        marks.insert(0, 0)
    out = []
    for start, end in zip(marks, marks[1:] + [len(text)]):
        part = text[start:end].rstrip("\n")
        head, _, body = part.partition("\n") if part.startswith("## ") else ("", "", part)
        if not (head or body):
            continue
        out.append({"title": head[3:], "body": fill(body), "authored": "{persona}" in body or "{instructions}" in body})
    return out


def build_vca_prompts(task, manifest_sha: str | None = None) -> dict[str, Any] | None:
    """The assembled system prompt per adaptive coworker, section by section."""
    loaded = _load_builder()
    if loaded is None:
        return None
    build_vca_turn_system_prompt, build_vca_wake_message = loaded

    from coworker_bench.compiler.prompt import fs_surface_lines

    actors: list[dict[str, Any]] = []
    for actor in task.played:
        vca = actor.vca
        if vca.kind != "adaptive" or not (vca.persona and vca.instructions):
            continue
        surface = fs_surface_lines(task, actor.id)
        fill = lambda text: build_vca_turn_system_prompt(  # noqa: E731
            _Shim(text, vca.persona, vca.instructions, surface)  # noqa: B023 - called only in this iteration
        )
        actors.append(
            {
                "actorId": actor.id,
                "name": actor.name,
                "sections": _sections(task.coworker_prompt(actor), fill),
                # A made-up wake, so a reader sees the shape of a user turn.
                "wakeExample": build_vca_wake_message(
                    "FROM a colleague — '<the item that arrived for you, verbatim>'", "delivery"
                ),
            }
        )
    if not actors:
        return None
    return {
        "turnMode": "history",
        "note": (
            "The system turn each coworker receives, assembled. Constant across wakes: what "
            "arrived, and what this coworker did on every earlier wake, are user/assistant "
            "turns after it."
        ),
        # Compile passes none: build/ is rewritten by every compile, so it cannot be stale.
        "manifestSha": manifest_sha,
        "actors": actors,
    }


def write_vca_prompts(task, out: Path, manifest_sha: str | None = None) -> Path | None:
    payload = build_vca_prompts(task, manifest_sha)
    if payload is None:
        return None
    path = Path(out) / VCA_PROMPTS_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
