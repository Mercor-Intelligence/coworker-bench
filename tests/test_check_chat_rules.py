"""`check` refuses a scripted chat line or trigger that the chat app would refuse or never see."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from coworker_bench.check import check_task

ROOT = Path(__file__).resolve().parents[1]
FIRST_TASK = ROOT / "examples" / "first-task"
PROBE = ROOT / "tests" / "fixtures" / "probe"
AT = "2027-03-09T10:00:00-05:00"


def first_task() -> dict:
    return json.loads((FIRST_TASK / "task.manifest.json").read_text())


def task_dir(tmp_path: Path, manifest: dict) -> Path:
    out = tmp_path / "task"
    shutil.copytree(FIRST_TASK, out, ignore=shutil.ignore_patterns("build"))
    (out / "task.manifest.json").write_text(json.dumps(manifest))
    return out


def add_move(manifest: dict, actor_id: str, move: dict) -> None:
    actor = next(a for a in manifest["actors"] if a["id"] == actor_id)
    actor["vca"].setdefault("moves", []).append(move)


def chat_errors(path: Path) -> list:
    return [f for f in check_task(path, "static") if f.check == "chat" and f.severity == "error"]


def post(channel: str, text: str = "Press 2 is back.") -> dict:
    return {"tool": "chat_server_post_message", "args": {"request": {"channel_id": channel, "message": text}}}


def speaker_outside_by_surface(m: dict) -> None:
    # Owen is in press_floor only; dm_priya is the agent and Priya.
    add_move(
        m,
        "owen_vca",
        {"id": "mv-owen-dm", "trigger": {"at": AT}, "say": {"content": "Press 2 is back.", "surface": "dm_priya"}},
    )


def speaker_outside_by_action(m: dict) -> None:
    add_move(m, "owen_vca", {"id": "mv-owen-dm", "trigger": {"at": AT}, "say": {"action": post("dm_priya")}})


def speaker_outside_by_reaction(m: dict) -> None:
    add_move(
        m,
        "owen_vca",
        {
            "id": "mv-owen-react",
            "trigger": {"at": AT},
            "say": {
                "action": {
                    "tool": "chat_server_add_reaction",
                    "args": {
                        "request": {
                            "channel_id": "dm_priya",
                            "post_id": "dm_priya/pdm0001/pdm0001",
                            "emoji_name": "\U0001f440",
                        }
                    },
                }
            },
        },
    )


def event_into_missing_channel(m: dict) -> None:
    m["environment"]["events"].append(
        {
            "id": "ev-ghost",
            "source": "Facilities",
            "trigger": {"at": AT},
            "action": post("press_room", "Dock door is fixed."),
        }
    )


def trigger_on_a_space_the_agent_is_not_in(m: dict) -> None:
    for space in next(a for a in m["environment"]["apps"] if a["type"] == "chat")["spaces"]:
        if space["id"] == "press_floor":
            space["members"].remove("target_agent")
    add_move(
        m,
        "priya_vca",
        {
            "id": "mv-priya-thanks",
            "trigger": {"onAgentAction": {"does": "post", "to": "press_floor"}},
            "say": {"content": "Thanks, saw it.", "surface": "dm_priya"},
        },
    )


@pytest.mark.parametrize(
    "mutate, kind, where",
    [
        (speaker_outside_by_surface, "speaker-not-member", "mv-owen-dm"),
        (speaker_outside_by_action, "speaker-not-member", "mv-owen-dm"),
        (speaker_outside_by_reaction, "speaker-not-member", "mv-owen-react"),
        (event_into_missing_channel, "channel-missing", "ev-ghost"),
        (trigger_on_a_space_the_agent_is_not_in, "agent-not-member", "mv-priya-thanks"),
    ],
)
def test_check_refuses_a_chat_setup_that_cannot_work(mutate, kind, where, tmp_path):
    manifest = first_task()
    mutate(manifest)
    errors = chat_errors(task_dir(tmp_path, manifest))
    assert [(f.kind, f.where) for f in errors] == [(kind, where)], errors


def test_a_world_event_may_post_into_any_declared_space(tmp_path):
    manifest = first_task()
    manifest["environment"]["events"].append(
        {
            "id": "ev-dock",
            "source": "Facilities",
            "trigger": {"at": AT},
            "action": post("dm_priya", "Dock door is fixed."),
        }
    )
    assert chat_errors(task_dir(tmp_path, manifest)) == []


def test_a_member_speaking_in_their_own_space_is_fine(tmp_path):
    manifest = first_task()
    add_move(
        manifest, "owen_vca", {"id": "mv-owen-floor", "trigger": {"at": AT}, "say": {"action": post("press_floor")}}
    )
    add_move(
        manifest,
        "priya_vca",
        {
            "id": "mv-priya-thanks",
            "trigger": {"onAgentAction": {"does": "post", "to": "press_floor"}},
            "say": {"content": "Thanks, saw it.", "surface": "dm_priya"},
        },
    )
    assert chat_errors(task_dir(tmp_path, manifest)) == []


@pytest.mark.parametrize("folder", [FIRST_TASK, PROBE])
def test_the_shipped_tasks_still_pass(folder):
    assert [f for f in check_task(folder, "static") if f.severity == "error"] == []
