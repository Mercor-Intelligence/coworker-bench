"""The agent's mount table holds only the shared spaces it is a member of."""

from __future__ import annotations

import json
from pathlib import Path

from coworker_bench.compiler.fs_tenancy import build_fs_tenancy
from coworker_bench.task.identity import COORDINATOR_ID, TA_ID
from coworker_bench.task.loader import parse_manifest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "first-task" / "task.manifest.json"


def _table(members: list[str]) -> dict:
    raw = json.loads(EXAMPLE.read_text())
    for app in raw["environment"]["apps"]:
        if app["type"] == "filesystem":
            app["spaces"][0]["members"] = members
    return build_fs_tenancy(parse_manifest(raw))


def test_an_agent_left_off_the_drive_gets_no_mount_onto_it():
    table = _table(["priya_vca"])
    assert table[TA_ID] == [], table[TA_ID]
    assert {m["prefix"]: m["physical"] for m in table["priya_vca"]}["/filesystem"] == "/filesystem"
    assert {m["prefix"]: m["physical"] for m in table[COORDINATOR_ID]}["/"] == "/filesystem"


def test_a_member_agent_keeps_the_drive_and_its_catch_all():
    table = _table(["target_agent", "priya_vca"])
    assert table[TA_ID] == [
        {"prefix": "/filesystem", "physical": "/filesystem", "mode": "rw"},
        {"prefix": "/", "physical": "/filesystem", "mode": "rw"},
    ]
