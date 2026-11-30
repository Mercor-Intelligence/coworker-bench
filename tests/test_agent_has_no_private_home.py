"""The agent has no private /home folder."""

from __future__ import annotations

from pathlib import Path

from coworker_bench.compiler.fs_tenancy import build_fs_tenancy
from coworker_bench.task.identity import TA_ID
from coworker_bench.task.loader import load_manifest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "first-task"


def test_the_agent_has_no_private_home_and_coworkers_keep_theirs():
    task = load_manifest(EXAMPLE / "task.manifest.json")
    table = build_fs_tenancy(task)
    agent = {m["prefix"]: m["physical"] for m in table[TA_ID]}
    assert "/home" not in agent, agent
    assert agent["/"] == "/filesystem"
    assert not any("agent_filesystems" in p for p in agent.values()), agent
    coworkers = [aid for aid in table if aid not in (TA_ID, "coordinator")]
    assert coworkers
    for aid in coworkers:
        assert any(m["prefix"] == "/home" for m in table[aid]), (aid, table[aid])
