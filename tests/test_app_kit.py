"""The apps' shared base: calls run one at a time, and a file is never seen half-written."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[1] / "src" / "coworker_bench" / "environment" / "apps" / "_shared" / "app_kit"
    ),
)
from app_kit import (
    LastSeen,
    run_one_at_a_time,
    write_bytes,
    write_json,
)


def test_two_read_then_write_calls_at_once_lose_nothing(tmp_path):
    store = tmp_path / "messages.json"
    store.write_text(json.dumps({"messages": []}))

    def post(i: int) -> None:
        data = json.loads(store.read_text())
        time.sleep(0.001)  # widen the gap between read and write, as a slow tool would
        data["messages"].append(i)
        write_json(store, data)

    def call(i: int) -> None:
        asyncio.run(run_one_at_a_time(post, i))

    threads = [threading.Thread(target=call, args=(i,)) for i in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(json.loads(store.read_text())["messages"]) == list(range(50))


def test_a_reader_never_sees_a_half_written_file(tmp_path):
    target = tmp_path / "big.json"
    write_json(target, {"n": 0, "pad": "x" * 200_000})
    stop, torn = threading.Event(), []

    def reader() -> None:
        while not stop.is_set():
            try:
                json.loads(target.read_text())
            except ValueError:
                torn.append(1)

    t = threading.Thread(target=reader)
    t.start()
    for n in range(200):
        write_json(target, {"n": n, "pad": "x" * 200_000})
    stop.set()
    t.join()
    assert torn == []


def test_a_failed_write_leaves_the_old_file_and_no_temp_file(tmp_path):
    target = tmp_path / "f.bin"
    write_bytes(target, b"old")

    with pytest.raises(TypeError):
        write_bytes(target, "not bytes")  # type: ignore[arg-type]
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["f.bin"]


def test_a_saved_file_keeps_its_mode(tmp_path):
    target = tmp_path / "f.txt"
    target.write_text("x")
    target.chmod(0o600)
    write_bytes(target, b"y")
    assert target.stat().st_mode & 0o777 == 0o600


def test_a_call_whose_caller_gave_up_while_waiting_never_runs():
    ran: list[str] = []

    def tool(name: str, seconds: float) -> str:
        time.sleep(seconds)
        ran.append(name)
        return name

    async def scenario() -> str:
        first = asyncio.create_task(run_one_at_a_time(tool, "first", 0.2))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(run_one_at_a_time(tool, "second", 0))
        await asyncio.sleep(0.05)
        second.cancel()
        result = await first
        await asyncio.sleep(0.1)
        return result

    assert asyncio.run(scenario()) == "first"
    assert ran == ["first"]


def test_last_seen_flags_a_layout_that_moved_under_a_caller():
    seen = LastSeen()
    assert not seen.changed("agent", "/r.docx", "v1")  # never looked: nothing to go stale
    seen.remember("agent", "/r.docx", "v1")
    assert not seen.changed("agent", "/r.docx", "v1")
    assert seen.changed("agent", "/r.docx", "v2")
    assert not seen.changed("jordan", "/r.docx", "v2")  # each caller has its own view


def test_last_seen_a_write_keeps_a_current_view_current_and_an_old_view_old():
    seen = LastSeen()
    seen.remember("agent", "/r.docx", "v1")
    seen.wrote("agent", "/r.docx", "v1", "v2")  # the agent's own change on what it had seen
    assert not seen.changed("agent", "/r.docx", "v2")
    seen.wrote("jordan", "/r.docx", "v2", "v3")
    seen.wrote("agent", "/r.docx", "v3", "v4")  # written over jordan's change it never saw
    assert seen.changed("agent", "/r.docx", "v4")
