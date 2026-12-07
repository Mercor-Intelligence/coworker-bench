"""assignment.deliverables rendered into the agent's onboarding, for runs set to show them."""

from __future__ import annotations

from pathlib import Path


def render_deliverables(task) -> str | None:
    """A markdown section describing the expected output artifacts, or None if the task declares none."""
    dels = task.assignment.deliverables
    if not dels:
        return None
    lines = ["", "## Deliverables (team convention — how to instantiate your output)", ""]
    lines += [f"- **`{d.path}`** — {d.description}" if d.path else f"- {d.description}" for d in dels]
    lines.append("")
    return "\n".join(lines)


def write_deliverables_into_onboarding(task, build_dir) -> bool:
    """Append the deliverables section to the onboarding README (else create DELIVERABLES.md). True if a doc carries it."""
    section = render_deliverables(task)
    if section is None:
        return False
    onboarding = Path(build_dir) / "seed_filesystem" / "onboarding"
    onboarding.mkdir(parents=True, exist_ok=True)
    readme = onboarding / "README.md"
    if readme.exists():
        readme.write_text(readme.read_text() + "\n" + section)
    else:
        (onboarding / "DELIVERABLES.md").write_text(section.lstrip("\n"))
    return True
