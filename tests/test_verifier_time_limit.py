"""Harbor's verifier time limit covers the grade's worst case, so a slow judge cannot be killed before
reward.json is written.
"""

from __future__ import annotations

import re
from pathlib import Path

from coworker_bench.grader.judge import MAX_REASKS

TASK_TOML = Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "harbor" / "templates" / "task.toml"
# Time outside the judge sessions: the snapshot, the world summary, session start and stop, scoring.
MARGIN_SEC = 1800


def _section(text: str, name: str) -> str:
    return text.split(f"\n[{name}]\n", 1)[1].split("\n[", 1)[0]


def test_the_verifier_limit_covers_every_judge_session_with_margin():
    text = TASK_TOML.read_text(encoding="utf-8")
    verifier_limit = float(re.search(r"^timeout_sec = ([\d.]+)$", _section(text, "verifier"), re.M).group(1))
    judge_default = int(re.search(r'CB_JUDGE_TIMEOUT_SEC = "\$\{\{CB_JUDGE_TIMEOUT_SEC:-(\d+)\}\}"', text).group(1))
    sessions = 1 + MAX_REASKS + 1
    assert verifier_limit >= sessions * judge_default + MARGIN_SEC, (verifier_limit, sessions, judge_default)
