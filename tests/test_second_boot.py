"""Booting the world again on the same disk starts a fresh day."""

from __future__ import annotations

import pytest

pytest.importorskip("fastmcp")

from coworker_bench.environment import boot
from coworker_bench.environment.coordinator import runtime


def test_a_second_boot_clears_the_last_attempt(tmp_path, monkeypatch):
    apps_data, fs = tmp_path / "apps_data", tmp_path / "filesystem"
    monkeypatch.setattr(boot, "APPS_DATA", apps_data)
    monkeypatch.setattr(boot, "FILESYSTEM", fs)
    world = tmp_path / "world"
    (world / "coordinator_state" / "config").mkdir(parents=True)
    (world / "coordinator_state" / "config" / "config.json").write_text("{}")
    (world / "seed_filesystem" / "docs").mkdir(parents=True)
    (world / "seed_filesystem" / "docs" / "plan.md").write_text("seeded")

    # What the first attempt left behind.
    old = apps_data / ".coordinator"
    (old / "agent_meta" / "target_agent").mkdir(parents=True)
    (old / "agent_meta" / "target_agent" / "signed_off.json").write_text('{"signed_off": true}')
    (old / runtime.RUN_END_FILENAME).write_text('{"reason": "sign_off", "at": "x"}')
    (apps_data / "mail").mkdir()
    (apps_data / "mail" / "sent.mbox").write_text("From the first attempt")
    (fs / "docs").mkdir(parents=True)
    (fs / "docs" / "plan.md").write_text("edited by the first attempt")
    (fs / "notes.txt").write_text("written by the first attempt")
    (fs / "link").symlink_to(fs / "notes.txt")

    boot._seed(world)

    assert sorted(p.relative_to(fs).as_posix() for p in fs.rglob("*")) == ["docs", "docs/plan.md"]
    assert (fs / "docs" / "plan.md").read_text() == "seeded"
    files = sorted(p.relative_to(apps_data).as_posix() for p in apps_data.rglob("*") if p.is_file())
    assert files == [".coordinator/config/config.json"]
