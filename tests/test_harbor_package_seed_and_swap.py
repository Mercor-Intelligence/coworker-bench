"""Packaging keeps every seed file for the world and the verifier, and never loses the last good package to a
failed re-package.
"""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from coworker_bench.harbor.package import render_package

SEED_NAMES = ("task.json", "trajectory.json", "agent_config.json", "vca_prompts.json")


def _task(root: Path) -> Path:
    task = root / "sample"
    build = task / "build"
    seed = build / "seed_filesystem"
    (seed / "config").mkdir(parents=True)
    for name in SEED_NAMES:
        (seed / "config" / name).write_text("{}")
        (seed / name).write_text("{}")
    (seed / "keep.txt").write_text("x")
    (build / "agent_config.json").write_text(json.dumps({"agent_config_values": {"timeout": 60}}))
    (build / "initial_messages.json").write_text("[]")
    (build / "orchestrator_extra_args.json").write_text("{}")
    (build / "trajectory.json").write_text("[]")
    (task / "task.manifest.json").write_text("{}")
    return task


def _render(task: Path, out: Path):
    model = SimpleNamespace(goldExecution=None, model_dump=lambda **kwargs: {})
    with patch("coworker_bench.harbor.package.load_manifest", return_value=model):
        return render_package(task, out, snapshot="pinned")


def _files(root: Path) -> set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


class SeedFilesTests(unittest.TestCase):
    def test_seed_files_named_like_build_files_reach_world_and_verifier(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = _render(_task(Path(tmp)), Path(tmp) / "out")
            world = pkg.out_dir / "environment" / "world"
            for seed in (world / "seed" / "files", pkg.out_dir / "tests" / "seed" / "files"):
                for name in SEED_NAMES:
                    self.assertTrue((seed / name).is_file(), f"{seed}/{name}")
                    self.assertTrue((seed / "config" / name).is_file(), f"{seed}/config/{name}")
            self.assertEqual(_files(world / "seed" / "files"), _files(pkg.out_dir / "tests" / "seed" / "files"))

    def test_top_level_build_files_stay_out_of_the_world(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = _render(_task(Path(tmp)), Path(tmp) / "out").out_dir / "environment" / "world"
            for name in ("trajectory.json", "agent_config.json", "initial_messages.json"):
                self.assertFalse((world / name).exists(), name)


class RepackageTests(unittest.TestCase):
    def test_broken_manifest_leaves_the_old_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = _task(Path(tmp))
            pkg = _render(task, Path(tmp) / "out")
            before = _files(pkg.out_dir)
            (pkg.out_dir / "marker.txt").write_text("old")
            with (
                patch("coworker_bench.harbor.package.load_manifest", side_effect=ValueError("bad manifest")),
                self.assertRaises(ValueError),
            ):
                render_package(task, Path(tmp) / "out", snapshot="pinned")
            self.assertEqual(_files(pkg.out_dir), before | {"marker.txt"})

    def test_failure_after_the_build_started_leaves_the_old_package_and_no_debris(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = _task(Path(tmp))
            pkg = _render(task, Path(tmp) / "out")
            (pkg.out_dir / "marker.txt").write_text("old")
            with (
                patch("coworker_bench.harbor.package.instruction_text", side_effect=RuntimeError("boom")),
                self.assertRaises(RuntimeError),
            ):
                _render(task, Path(tmp) / "out")
            self.assertTrue((pkg.out_dir / "marker.txt").is_file())
            self.assertEqual([p.name for p in (Path(tmp) / "out").iterdir()], ["sample"])

    def test_repackage_replaces_the_old_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            task = _task(Path(tmp))
            pkg = _render(task, Path(tmp) / "out")
            (pkg.out_dir / "stale.txt").write_text("old")
            again = _render(task, Path(tmp) / "out")
            self.assertEqual(again.out_dir, pkg.out_dir)
            self.assertFalse((again.out_dir / "stale.txt").exists())
            self.assertEqual([p.name for p in (Path(tmp) / "out").iterdir()], ["sample"])


if __name__ == "__main__":
    unittest.main()
