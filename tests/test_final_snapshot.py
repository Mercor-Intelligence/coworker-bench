"""The final snapshot waits for the world to go quiet, and survives files changing under it."""

from __future__ import annotations

import asyncio
import gzip
import os
import stat
import tarfile
from pathlib import Path

import pytest

pytest.importorskip("fastmcp")

from fastmcp import Client, FastMCP

from coworker_bench.environment import boot
from coworker_bench.environment.coordinator import runtime
from coworker_bench.environment.coordinator.middleware import (
    CoordinatorToolCallMiddleware,
)


@pytest.fixture
def drive(tmp_path, monkeypatch):
    """Point the archive at a scratch `filesystem` root instead of the container's /filesystem."""
    root = tmp_path / "filesystem"
    root.mkdir()
    real_iter = boot._iter_paths
    monkeypatch.setattr(boot, "SNAPSHOT_ROOTS", ("filesystem",))
    monkeypatch.setattr(boot, "_iter_paths", lambda _root, prefix: real_iter(root, prefix))
    return root


def members(part: Path) -> dict[str, bytes]:
    with tarfile.open(part) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def test_a_file_that_vanishes_mid_archive_is_skipped(drive, tmp_path, monkeypatch):
    """A file that vanishes mid-archive must be skipped. finalize must not answer 404 with no
    snapshot written."""
    (drive / "keep.txt").write_text("kept")
    ghost = drive / "scratch.tmp"
    ghost.write_text("about to go")
    real_iter = boot._iter_paths

    def listing_then_delete(root, prefix):
        for path, arcname in real_iter(root, prefix):
            if path == ghost:
                ghost.unlink()  # gone between the listing and the read
            yield path, arcname

    monkeypatch.setattr(boot, "_iter_paths", listing_then_delete)
    part = tmp_path / "snap.part"
    boot._write_archive(part)
    assert members(part) == {"filesystem/keep.txt": b"kept"}


def test_a_symlink_is_archived_as_a_link_not_its_target(drive, tmp_path):
    """A link the agent makes must not pull a file from outside the drive into the graded snapshot."""
    secret = tmp_path / "outside" / "config.json"
    secret.parent.mkdir()
    secret.write_text("coworker instructions")
    (drive / "leak").symlink_to(secret)
    (drive / "note.txt").write_text("mine")
    part = tmp_path / "snap.part"
    boot._write_archive(part)
    with tarfile.open(part) as tar:
        link = tar.getmember("filesystem/leak")
        assert link.issym() and link.linkname == str(secret)
        assert tar.extractfile("filesystem/note.txt").read() == b"mine"
    assert b"coworker instructions" not in gzip.decompress(part.read_bytes())


def test_a_failed_archive_write_is_not_skipped(drive, tmp_path, monkeypatch):
    """A write error is the archive's fault, not an unreadable file: finalize must not publish it."""
    (drive / "note.txt").write_text("mine")

    def full_disk(self, tarinfo, fileobj=None):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tarfile.TarFile, "addfile", full_disk)
    with pytest.raises(OSError, match="No space left"):
        boot._write_archive(tmp_path / "snap.part")


def test_a_file_that_shrinks_mid_archive_does_not_corrupt_it(drive, tmp_path, monkeypatch):
    """A file that shrinks before the read must not corrupt the archive. tar must not trust the size
    it saw at stat time and fail the snapshot with 'unexpected end of data'."""
    (drive / "report.txt").write_text("final words")
    real_gettarinfo = tarfile.TarFile.gettarinfo

    def stale_size(self, *args, **kwargs):
        info = real_gettarinfo(self, *args, **kwargs)
        info.size += 100  # the size at stat time, before the writer truncated it
        return info

    monkeypatch.setattr(tarfile.TarFile, "gettarinfo", stale_size)
    part = tmp_path / "snap.part"
    boot._write_archive(part)
    monkeypatch.setattr(tarfile.TarFile, "gettarinfo", real_gettarinfo)
    assert members(part) == {"filesystem/report.txt": b"final words"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A coordinator in front of a fake app whose one tool takes a moment to finish its write."""
    monkeypatch.setenv("MCP_GATEWAY_URL", "http://127.0.0.1:1/mcp")
    monkeypatch.setenv(boot.WORLD_LOGS_ENV, str(tmp_path / "logs"))
    coordinator = runtime.Coordinator(root=tmp_path / "coordinator")
    runtime.set_coordinator_for_tests(coordinator)
    writes: list[str] = []
    app = FastMCP("world")

    @app.tool(name="sheets_server_edit")
    async def edit() -> dict:
        writes.append("started")
        await asyncio.sleep(0.5)
        writes.append("finished")
        return {"ok": True}

    app.add_middleware(CoordinatorToolCallMiddleware())
    yield app, coordinator, writes
    runtime.set_coordinator_for_tests(None)


def test_the_snapshot_waits_for_a_call_in_flight(world, monkeypatch):
    """The snapshot must wait for a call in flight, so the archive is not taken while an edit is
    still writing."""
    app, _, writes = world
    seen_at_archive: list[list[str]] = []
    monkeypatch.setattr(
        boot, "_write_archive", lambda part: (seen_at_archive.append(list(writes)), part.write_bytes(b"x"))
    )

    async def go():
        async with Client(app) as client:
            call = asyncio.create_task(client.call_tool("sheets_server_edit", {}))
            while not writes:
                await asyncio.sleep(0.01)
            await boot.write_final_snapshot()
            await call

    asyncio.run(go())
    assert seen_at_archive == [["started", "finished"]]


def test_the_wait_is_bounded(world, monkeypatch):
    """A call that never finishes delays the snapshot by the bound, not forever."""
    _, coordinator, _ = world
    monkeypatch.setattr(boot, "QUIESCE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"x"))

    async def go():
        stuck = asyncio.Event()

        async def hold():
            async with coordinator.working():
                await stuck.wait()

        holder = asyncio.create_task(hold())
        await asyncio.sleep(0)
        out = await asyncio.wait_for(boot.write_final_snapshot(), timeout=5)
        stuck.set()
        await holder
        return out

    assert asyncio.run(go())["written"] is True


def test_a_coworker_turn_counts_as_work_in_flight(world, monkeypatch):
    """A coworker's turn must count as work in flight, so a snapshot cannot miss its reply."""
    _, coordinator, _ = world
    seen: list[int] = []

    async def turn(event_id, action, completion_id):
        seen.append(coordinator._in_flight)
        return "completed", {}

    monkeypatch.setattr(coordinator, "_run_coworker_wake", turn)
    asyncio.run(coordinator._run_agent_action("e", None))
    assert seen == [1]
    assert coordinator._in_flight == 0


def test_a_full_disk_while_reading_a_file_is_not_skipped(drive, tmp_path, monkeypatch):
    """A full disk while reading a file must not skip it. A disk filling up while a large file is
    spooled must not drop that file and still publish the snapshot."""
    (drive / "big.bin").write_bytes(b"x" * 10)

    def full_disk(source, target, *args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(boot.shutil, "copyfileobj", full_disk)
    with pytest.raises(OSError, match="No space left"):
        boot._write_archive(tmp_path / "snap.part")


def test_an_io_error_on_a_present_file_is_not_skipped(drive, tmp_path, monkeypatch):
    """EIO on a file that is still there must not be logged as 'could not be read safely' and leave
    the file out of the graded snapshot."""
    (drive / "report.txt").write_text("final words")
    real_open = boot.os.open

    def broken_disk(path, *args, **kwargs):
        if str(path).endswith("report.txt"):
            raise OSError(5, "Input/output error")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(boot.os, "open", broken_disk)
    with pytest.raises(OSError, match="Input/output error"):
        boot._write_archive(tmp_path / "snap.part")


def test_a_file_swapped_for_a_link_mid_archive_is_skipped(drive, tmp_path, monkeypatch):
    """The open does not follow links, so a file swapped for a link after the listing is left out."""
    (drive / "keep.txt").write_text("kept")
    swapped = drive / "swapped.txt"
    swapped.write_text("about to become a link")
    real_gettarinfo = tarfile.TarFile.gettarinfo

    def swap_after_stat(self, name=None, *args, **kwargs):
        info = real_gettarinfo(self, name, *args, **kwargs)
        if Path(name) == swapped:
            swapped.unlink()
            swapped.symlink_to(drive / "keep.txt")
        return info

    monkeypatch.setattr(tarfile.TarFile, "gettarinfo", swap_after_stat)
    part = tmp_path / "snap.part"
    boot._write_archive(part)
    monkeypatch.setattr(tarfile.TarFile, "gettarinfo", real_gettarinfo)
    assert members(part) == {"filesystem/keep.txt": b"kept"}


@pytest.mark.parametrize("when", ["after the listing", "after the stat"])
def test_a_file_swapped_for_a_folder_mid_archive_is_skipped(drive, tmp_path, monkeypatch, when):
    """A file swapped for a folder mid-archive must be skipped. The read raises IsADirectoryError,
    which counts as a change under us, so finalize must not fail and the snapshot must be published."""
    (drive / "keep.txt").write_text("kept")
    swapped = drive / "swapped.txt"
    swapped.write_text("about to become a folder")

    def to_folder():
        swapped.unlink()
        swapped.mkdir()

    if when == "after the listing":
        real_iter = boot._iter_paths

        def listing_then_swap(root, prefix):
            for path, arcname in real_iter(root, prefix):
                if path == swapped:
                    to_folder()
                yield path, arcname

        monkeypatch.setattr(boot, "_iter_paths", listing_then_swap)
    else:
        real_gettarinfo = tarfile.TarFile.gettarinfo

        def swap_after_stat(self, name=None, *args, **kwargs):
            info = real_gettarinfo(self, name, *args, **kwargs)
            if Path(name) == swapped:
                to_folder()
            return info

        monkeypatch.setattr(tarfile.TarFile, "gettarinfo", swap_after_stat)
    part = tmp_path / "snap.part"
    boot._write_archive(part)
    monkeypatch.undo()
    assert members(part) == {"filesystem/keep.txt": b"kept"}


def test_quiet_means_nothing_in_flight_even_if_new_work_starts_at_once(world):
    """quiesce must not wait on the event alone. When the last piece of work ends and a new one
    starts before the waiter resumes, quiesce must not return True with work in flight."""
    _, coordinator, _ = world

    async def go():
        first_done = asyncio.Event()
        second_done = asyncio.Event()

        async def back_to_back():
            async with coordinator.working():
                await first_done.wait()
            # No await between the two: the count touches zero and new work starts at once.
            async with coordinator.working():
                await second_done.wait()

        worker = asyncio.create_task(back_to_back())
        await asyncio.sleep(0)
        waiter = asyncio.create_task(coordinator.quiesce(timeout=5))
        await asyncio.sleep(0)
        first_done.set()
        await asyncio.sleep(0.05)
        in_flight_while_waiting = coordinator._in_flight
        returned_early = waiter.done()
        second_done.set()
        quiet = await waiter
        await worker
        return in_flight_while_waiting, returned_early, quiet, coordinator._in_flight

    assert asyncio.run(go()) == (1, False, True, 0)


def test_a_snapshot_taken_with_work_still_in_flight_is_a_world_fault(world, monkeypatch):
    """A quiesce timeout is a world fault in the run end, since the archive may hold a half-done write,
    and run health makes the run VOID."""
    import json

    from coworker_bench.grader.health import assess
    from coworker_bench.grader.run import Run
    from coworker_bench.task.model import Task
    from coworker_bench.task.run_bundle import RUN_END_PATH

    _, coordinator, _ = world
    monkeypatch.setattr(boot, "QUIESCE_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(boot, "_write_archive", lambda part: part.write_bytes(b"x"))

    async def go():
        stuck = asyncio.Event()

        async def hold():
            async with coordinator.working():
                await stuck.wait()

        holder = asyncio.create_task(hold())
        await asyncio.sleep(0)
        await boot.write_final_snapshot("stopped")
        stuck.set()
        await holder

    asyncio.run(go())
    end = json.loads((coordinator.store.root / runtime.RUN_END_FILENAME).read_text())
    assert any("still in flight" in fault for fault in end["world_faults"])
    probe = Path(__file__).parent / "fixtures" / "probe" / "task.manifest.json"
    health = assess(Task.model_validate(json.loads(probe.read_text())), Run({RUN_END_PATH: json.dumps(end).encode()}))
    assert health.verdict == "VOID"


def test_the_snapshot_is_readable_only_by_its_owner(drive, world, tmp_path):
    """The snapshot holds all of app data, on a volume whose folder the agent's code can read. It is
    written 0600 from its first byte and keeps that mode when it is moved into place."""
    (drive / "note.txt").write_text("mine")
    old = os.umask(0o022)  # the usual umask, under which a plain open would make it 0644
    try:
        part = tmp_path / "snap.part"
        boot._write_archive(part)
        assert stat.S_IMODE(part.stat().st_mode) == 0o600
        assert members(part) == {"filesystem/note.txt": b"mine"}
        out = asyncio.run(boot.write_final_snapshot())
    finally:
        os.umask(old)
    final = tmp_path / "logs" / boot.FINAL_SNAPSHOT_NAME
    assert out["written"] is True
    assert stat.S_IMODE(final.stat().st_mode) == 0o600
    assert members(final) == {"filesystem/note.txt": b"mine"}
