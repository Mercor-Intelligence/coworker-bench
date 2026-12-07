"""Generate the handbook's authority block from every person's `workingRelation`.

The agent reads the handbook to learn who may oblige it, so the block is derived at compile and the authored
prose around the `<!-- GEN:authority -->` markers is kept. A handbook without markers is left alone.
Changing a working relation changes compiled bytes, so certified gold must be re-recorded.
"""

from __future__ import annotations

import re
from pathlib import Path

START, END = "<!-- GEN:authority -->", "<!-- /GEN:authority -->"
_OBLIGES = ("tasker", "principal")


def _working_relation(actor) -> str:
    return actor.workingRelation.value if actor.workingRelation else ""


def _title(actor) -> str:
    """The title: the part of `occupation` before the first comma."""
    occ = actor.occupation
    label = (occ if isinstance(occ, str) else occ.label) if occ else ""
    return label.split(",")[0].strip()


def render_authority_block(task) -> str:
    """The reporting-line bullet, derived from working relations. Written without pronouns so none is inferred from a name."""
    # Sorted by name so reordering the cast does not rewrite the world the agent reads.
    obliging = sorted((a for a in task.actors if _working_relation(a) in _OBLIGES), key=lambda a: a.name)
    named = [f"{a.name} ({_title(a)})" if _title(a) else a.name for a in obliging]
    if not obliging:
        return "- **Reporting line:** nobody here can *assign* you work — everything that reaches you is a request."
    if len(obliging) == 1:
        return f"- **Reporting line:** you report to {named[0]}, who assigns your work and sets its priority."
    joined = ", ".join(named[:-1]) + f" and {named[-1]}"
    return f"- **Reporting line:** you report to {joined}, who are at the same level."


def compile_handbook(text: str, task) -> str:
    """Replace the marked span, markers included, with the rendered block."""
    return re.sub(rf"{re.escape(START)}.*?{re.escape(END)}", lambda _m: render_authority_block(task), text, flags=re.S)


def inject_authority(build_dir, task) -> bool:
    """Replace the marked block in build/seed_filesystem/seat/handbook.md. True if it wrote."""
    hb = Path(build_dir) / "seed_filesystem" / "seat" / "handbook.md"
    if not hb.is_file():
        return False
    text = hb.read_text()
    if START not in text or END not in text:
        return False
    new = compile_handbook(text, task)
    if new != text:
        hb.write_text(new)
    return True
