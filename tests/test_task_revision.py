"""A task's revision key moves with its seeded world and nothing else."""

from __future__ import annotations

from coworker_bench.task.revision import world_sha


def seeded(tmp_path):
    (tmp_path / "seed_filesystem").mkdir()
    (tmp_path / "seed_filesystem" / "brief.md").write_text("hello")
    return tmp_path


def test_a_compiled_build_does_not_move_the_world_key(tmp_path):
    task = seeded(tmp_path)
    before = world_sha(task)
    (task / "seed_filesystem" / "build").mkdir()
    (task / "seed_filesystem" / "build" / "out.txt").write_text("compiled")
    assert world_sha(task) == before


def test_every_other_seeded_folder_moves_the_world_key(tmp_path):
    task = seeded(tmp_path)
    before = world_sha(task)
    for name in ("rollout", "_runs", "metric_runs"):
        (task / "seed_filesystem" / name).mkdir()
        (task / "seed_filesystem" / name / "notes.md").write_text(name)
        assert world_sha(task) != before
        before = world_sha(task)
