"""`vca.awayWindows` in the task file: spans when a delivery wakes no one, compiled into the world's delivery
config only where a task writes them. The world's side is in test_away_window_wakes.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from coworker_bench.compiler.coordinator import build_coordinator_config
from coworker_bench.task.model import Task

REPO = Path(__file__).resolve().parents[1]
PROBE = REPO / "tests" / "fixtures" / "probe"
WINDOWS = [
    {"from": "2027-01-05T08:00:00-04:00", "until": "2027-01-05T12:45:00-04:00"},
    {"from": "2027-01-05T14:00:00-04:00", "until": "2027-01-05T15:00:00-04:00"},
]


def world() -> dict:
    return json.loads((PROBE / "task.manifest.json").read_text())


def test_away_windows_compile_only_where_authored():
    assert "away_windows" not in build_coordinator_config(Task.model_validate(world()))["deliveries"]
    manifest = world()
    manifest["actors"][0]["vca"]["awayWindows"] = WINDOWS
    deliveries = build_coordinator_config(Task.model_validate(manifest))["deliveries"]
    assert deliveries["away_windows"] == {
        "mira_vca": [
            ["2027-01-05T08:00:00-04:00", "2027-01-05T12:45:00-04:00"],
            ["2027-01-05T14:00:00-04:00", "2027-01-05T15:00:00-04:00"],
        ]
    }


def test_an_empty_list_is_no_windows():
    manifest = world()
    manifest["actors"][0]["vca"]["awayWindows"] = []
    assert "away_windows" not in build_coordinator_config(Task.model_validate(manifest))["deliveries"]


@pytest.mark.parametrize(
    "windows, message",
    [
        ([{"from": "2027-01-05T08:00:00", "until": "2027-01-05T12:45:00-04:00"}], "needs UTC offsets"),
        ([{"from": "2027-01-05T12:45:00-04:00", "until": "2027-01-05T12:45:00-04:00"}], "ends before it starts"),
        ([{"from": "soon", "until": "2027-01-05T12:45:00-04:00"}], "not ISO"),
        (list(reversed(WINDOWS)), "time order"),
        ([WINDOWS[0], {"from": "2027-01-05T12:00:00-04:00", "until": "2027-01-05T13:00:00-04:00"}], "overlap"),
        ([{**WINDOWS[0], "note": "lunch"}], "note"),
    ],
)
def test_a_bad_window_is_refused(windows, message):
    manifest = world()
    manifest["actors"][0]["vca"]["awayWindows"] = windows
    with pytest.raises(ValidationError, match=message):
        Task.model_validate(manifest)


def test_away_and_away_windows_are_not_both_set():
    manifest = world()
    manifest["actors"][0]["vca"].update(away=True, awayWindows=WINDOWS)
    with pytest.raises(ValidationError, match="drop `awayWindows` or `away`"):
        Task.model_validate(manifest)


def test_a_task_dumps_with_its_wire_field_names_and_loads_back():
    manifest = world()
    manifest["goldPath"] = [
        {"n": 1, "phase": "act", "actor": "target_agent", "action": "Mail Mira.", "with": ["mira_vca"]}
    ]
    manifest["actors"][0]["vca"]["awayWindows"] = WINDOWS
    task = Task.model_validate(manifest)
    dumped = task.model_dump(mode="json")
    assert dumped["goldPath"][0]["with"] == ["mira_vca"] and "with_" not in dumped["goldPath"][0]
    assert dumped["actors"][0]["vca"]["awayWindows"][0]["from"] == WINDOWS[0]["from"]
    assert "from_" not in dumped["actors"][0]["vca"]["awayWindows"][0]
    assert Task.model_validate(dumped).model_dump(mode="json") == dumped
