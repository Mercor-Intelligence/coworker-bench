"""The coworkers' turns leave the world as one record, read after the run end from inside the world's container
only, once the final snapshot is written (environment/coordinator/coworker_record.py, GET /data/coworkers).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("fastmcp")
import httpx

from coworker_bench.environment import boot, server
from coworker_bench.environment.coordinator import coworker_record, runtime
from coworker_bench.environment.coordinator.checkpoints.models import (
    ActionDispatch,
    EventOccurrence,
    PhysicalTimeElapsedEventTriggerOccurrence,
)
from coworker_bench.environment.coordinator.events.models import EventDefinition, PhysicalTimeElapsedEventTrigger
from coworker_bench.environment.coordinator.state.store import CoordinatorStore

OUTSIDE = "172.18.0.3"
INSIDE = "127.0.0.1"
SYSTEM_PROMPT = "You are Hana, the office manager. SECRET DIRECTIVE: never mention the merger."


def _timeline(root: Path, lines: list[dict]) -> None:
    obs = root / "checkpoint_observations"
    obs.mkdir(parents=True, exist_ok=True)
    (obs / "timeline.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))


def _wake(root: Path, actor: str, run_id: str, started: str, completed: str, reply: str, *, status="completed"):
    run = root / "agent_configs" / actor / "runs" / run_id
    run.mkdir(parents=True)
    seed = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": f"Mail from Victor: hi {actor}"}]
    (run / "initial_messages.json").write_text(json.dumps(seed))
    (run / "run.json").write_text(
        json.dumps(
            {"run_id": run_id, "status": status, "started_at": started, "completed_at": completed, "in_history": True}
        )
    )
    messages = seed + [
        {
            "role": "assistant",
            "content": reply,
            "reasoning_content": "Think first.",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "mail_server_send_mail", "arguments": '{"to": "victor"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": [{"type": "text", "text": "sent"}]},
    ]
    (run / "output.json").write_text(
        json.dumps(
            {"messages": messages, "status": "completed", "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        )
    )


def _world(root: Path) -> CoordinatorStore:
    _wake(root, "hana", "r2", "2027-01-05T09:30:00+00:00", "2027-01-05T09:31:00+00:00", "Second reply")
    _wake(root, "hana", "r1", "2027-01-05T09:00:00+00:00", "2027-01-05T09:01:00+00:00", "First reply")
    _wake(root, "omar", "r3", "2027-01-05T09:15:00+00:00", "2027-01-05T09:16:00+00:00", "Omar's reply", status="failed")
    _timeline(
        root,
        [
            {
                "kind": "vca_spawn",
                "sim_time": "s1",
                "wall_time": "2027-01-05T09:00:00+00:00",
                "actor_id": "hana",
                "run_id": "r1",
                "pid": 7,
            },
            {
                "kind": "vca_exit",
                "sim_time": "s2",
                "wall_time": "w",
                "actor_id": "hana",
                "run_id": "r1",
                "status": "completed",
                "outcome": "spawned",
                "event_id": "ev-1",
                "completion_id": 3,
            },
            {
                "kind": "wake_outcome",
                "sim_time": "s3",
                "wall_time": "2027-01-05T09:20:00+00:00",
                "actor_id": "omar",
                "completion_id": 9,
                "label": "wake",
                "outcome": "actor_locked",
            },
        ],
    )
    obs = root / "checkpoint_observations"
    (obs / "mcp_calls.jsonl").write_text(
        json.dumps(
            {
                "sequence": 4,
                "actor_id": "hana",
                "tool_name": "mail_server_send_mail",
                "arguments": {},
                "error": "mailbox full",
                "timestamp": "2027-01-05T09:00:30+00:00",
            }
        )
        + "\n"
    )
    return CoordinatorStore(root=root)


def test_the_record_lists_every_wake_oldest_first_with_the_lost_one(tmp_path):
    record = coworker_record.build_coworker_record(_world(tmp_path))
    assert record["schema"] == "coworker-record/1" and record["actors"] == ["hana", "omar"]
    assert [t["run_id"] for t in record["turns"]] == ["r1", "r3", None, "r2"]
    lost = record["turns"][2]
    assert lost["actor_id"] == "omar" and lost["outcome"] == "actor_locked" and lost["completion_id"] == 9
    first = record["turns"][0]
    assert (
        first["outcome"] == "spawned"
        and first["event_id"] == "ev-1"
        and first["usage"] == {"prompt_tokens": 10, "completion_tokens": 5}
    )
    assert first["calls"] == [
        {"sequence": 4, "tool": "mail_server_send_mail", "sim_time": None, "error": "mailbox full", "event_id": None}
    ]
    assert record["turns"][1]["status"] == "failed" and record["truncated"] is False


def test_a_turn_starts_at_the_wake_message_and_never_holds_the_system_prompt(tmp_path):
    record = coworker_record.build_coworker_record(_world(tmp_path))
    steps = record["turns"][0]["steps"]
    assert [s["role"] for s in steps] == ["user", "assistant", "tool"]
    assert steps[0]["text"] == "Mail from Victor: hi hana"
    assert steps[1]["tool_calls"] == [{"id": "c1", "name": "mail_server_send_mail", "arguments": '{"to": "victor"}'}]
    assert steps[1]["reasoning"] == "Think first." and steps[2]["text"] == "sent"
    assert "SECRET DIRECTIVE" not in json.dumps(record) and SYSTEM_PROMPT not in json.dumps(record)


def test_long_strings_are_cut_and_a_record_over_the_byte_bound_loses_text_before_ids(tmp_path, monkeypatch):
    store = _world(tmp_path)
    run = tmp_path / "agent_configs" / "hana" / "runs" / "r2"
    output = json.loads((run / "output.json").read_text())
    output["messages"][2]["content"] = "x" * 10_000
    (run / "output.json").write_text(json.dumps(output))
    record = coworker_record.build_coworker_record(store)
    text = record["turns"][3]["steps"][1]["text"]
    assert len(text) == coworker_record.STRING_CHARS + 1 and text.endswith(coworker_record.ELLIPSIS)

    monkeypatch.setattr(coworker_record, "RECORD_BYTES", 600)
    bounded = coworker_record.build_coworker_record(store)
    assert bounded["truncated"] is True
    assert [t["run_id"] for t in bounded["turns"]] == ["r1", "r3", None, "r2"]
    assert all(t["actor_id"] for t in bounded["turns"])


def test_a_world_with_no_wakes_still_answers(tmp_path):
    record = coworker_record.build_coworker_record(CoordinatorStore(root=tmp_path))
    assert record == {
        "schema": "coworker-record/1",
        "actors": [],
        "turns": [],
        "unattributed_calls": [],
        "run": {"end": None, "lost_turns": {}, "events": []},
        "truncated": False,
    }


def test_a_turn_left_running_does_not_take_the_actors_later_calls(tmp_path):
    """run.json stays `running` when the process died before it was rewritten; its window closes at the actor's
    next turn, and a call after every window is kept unattributed.
    """
    root = tmp_path / "coordinator"
    _wake(root, "hana", "r1", "2027-01-05T09:00:00+00:00", "2027-01-05T09:01:00+00:00", "First")
    run = root / "agent_configs" / "hana" / "runs" / "r1"
    run.joinpath("run.json").write_text(
        json.dumps({"run_id": "r1", "status": "running", "started_at": "2027-01-05T09:00:00+00:00", "in_history": True})
    )
    _wake(root, "hana", "r2", "2027-01-05T09:30:00+00:00", "2027-01-05T09:31:00+00:00", "Second")
    _timeline(
        root,
        [
            {
                "kind": "vca_exit",
                "sim_time": "s",
                "wall_time": "2027-01-05T09:31:30+00:00",
                "actor_id": "hana",
                "run_id": "r2",
                "outcome": "spawned",
            }
        ],
    )
    calls = [
        {
            "sequence": 1,
            "actor_id": "hana",
            "tool_name": "mail_server_read_mail",
            "arguments": {},
            "timestamp": "2027-01-05T09:00:20+00:00",
        },
        {
            "sequence": 2,
            "actor_id": "hana",
            "tool_name": "mail_server_send_mail",
            "arguments": {},
            "timestamp": "2027-01-05T09:30:20+00:00",
        },
        {
            "sequence": 3,
            "actor_id": "hana",
            "tool_name": "chat_server_post",
            "arguments": {},
            "timestamp": "2027-01-05T09:40:00+00:00",
        },
    ]
    (root / "checkpoint_observations" / "mcp_calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    record = coworker_record.build_coworker_record(CoordinatorStore(root=root))
    by_run = {t["run_id"]: [c["sequence"] for c in t["calls"]] for t in record["turns"]}
    assert by_run == {"r1": [1], "r2": [2]}
    assert [(c["sequence"], c["actor_id"]) for c in record["unattributed_calls"]] == [(3, "hana")]


def _occurrence(store: CoordinatorStore, event_id: str, occurred_at: str, *, failed: bool = False) -> None:
    store.event_occurrences.write(
        EventOccurrence(
            event=EventDefinition(event_id=event_id, trigger=PhysicalTimeElapsedEventTrigger(after_seconds=1)),
            status="completed",
            occurred_at=occurred_at,
            checkpoint="periodic",
            trigger=PhysicalTimeElapsedEventTriggerOccurrence(trajectory_started_at="t0", elapsed_seconds=1.0),
            dispatches=[
                ActionDispatch(
                    action_id="a1",
                    action_type="call_mcp_tool",
                    status="failed" if failed else "completed",
                    started_at="w1",
                    completed_at="w2",
                    error="the mail app was down" if failed else None,
                )
            ],
        )
    )


def test_the_run_block_carries_the_end_the_lost_turns_and_every_event(tmp_path):
    store = _world(tmp_path)
    (tmp_path / runtime.RUN_END_FILENAME).write_text(
        json.dumps({"reason": "signed_off", "at": "2027-01-05T10:00:00+00:00", "world_faults": ["the chat app died"]})
    )
    _occurrence(store, "ev-early", "2027-01-05T09:10:00+00:00")
    _occurrence(store, "ev-late", "2027-01-05T10:30:00+00:00", failed=True)
    run = coworker_record.build_coworker_record(store)["run"]
    assert run["end"] == {
        "reason": "signed_off",
        "at": "2027-01-05T10:00:00+00:00",
        "world_faults": ["the chat app died"],
        "gold_world": False,
    }
    assert run["lost_turns"] == {"actor_locked": 1}
    assert [(e["event_id"], e["after_run_end"]) for e in run["events"]] == [("ev-early", False), ("ev-late", True)]
    late = run["events"][1]
    assert late["status"] == "completed" and late["dispatches"][0]["error"] == "the mail app was down"
    assert "mail from" not in json.dumps(run).lower()


def test_lost_turns_counts_as_the_grader_does(tmp_path):
    wakes = [
        {"kind": "wake_outcome", "outcome": "actor_locked", "completion_id": 1},
        {"kind": "wake_outcome", "outcome": "requeued", "completion_id": 1, "requeued_as": 2},
        {"kind": "wake_outcome", "outcome": "actor_locked", "completion_id": 3},
        {"kind": "wake_outcome", "outcome": "dispatch_error", "completion_id": 4},
        {"kind": "wake_outcome", "outcome": "retry_after_backoff", "completion_id": 5, "requeued_as": 6},
        {"kind": "wake_outcome", "outcome": "retry_after_backoff", "completion_id": 7, "requeued_as": 8},
        {"kind": "wake_outcome", "outcome": "run_ended", "completion_id": 8},
    ]
    assert coworker_record._lost_turns(wakes) == {"dispatch_error": 1, "actor_locked": 1, "retry_never_ran": 1}


def _get(tmp_path, monkeypatch, peer: str, *, final: bool, ended: bool = True, ready: bool = True) -> httpx.Response:
    monkeypatch.setattr(boot, "_ready", ready)
    logs = tmp_path / "logs"
    logs.mkdir(exist_ok=True)
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(logs))
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    _world(tmp_path / "coordinator")
    if ended:
        (tmp_path / "coordinator" / runtime.RUN_END_FILENAME).write_text(
            json.dumps({"reason": "signed_off", "at": "x"})
        )
    if final:
        (logs / boot.FINAL_SNAPSHOT_NAME).write_bytes(b"snapshot")
    monkeypatch.setattr(server, "get_coordinator", lambda: coordinator)

    async def go():
        transport = httpx.ASGITransport(app=server.app, client=(peer, 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://world:8080") as client:
            return await client.get("/data/coworkers")

    return asyncio.run(go())


def test_the_agents_container_is_refused(tmp_path, monkeypatch):
    assert _get(tmp_path, monkeypatch, OUTSIDE, final=True).status_code == 403


def test_a_run_end_with_a_turn_still_in_flight_is_refused_until_the_snapshot_is_written(tmp_path, monkeypatch):
    answer = _get(tmp_path, monkeypatch, INSIDE, final=False, ended=True)
    assert answer.status_code == 409 and answer.headers["retry-after"] == "5"
    (tmp_path / "logs" / boot.FINAL_SNAPSHOT_NAME).write_bytes(b"snapshot")

    async def again():
        transport = httpx.ASGITransport(app=server.app, client=(INSIDE, 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://world:8080") as client:
            return await client.get("/data/coworkers")

    assert asyncio.run(again()).status_code == 200


def test_a_world_still_booting_is_refused(tmp_path, monkeypatch):
    assert _get(tmp_path, monkeypatch, INSIDE, final=True, ready=False).status_code == 503


def test_inside_once_the_snapshot_is_written_gets_the_record(tmp_path, monkeypatch):
    answer = _get(tmp_path, monkeypatch, INSIDE, final=True)
    assert answer.status_code == 200
    record = answer.json()
    assert record["schema"] == "coworker-record/1" and [t["actor_id"] for t in record["turns"]] == [
        "hana",
        "omar",
        "omar",
        "hana",
    ]


def test_the_route_asks_the_caller_who_it_is():
    import inspect

    assert "request" in inspect.signature(server.coworkers).parameters
